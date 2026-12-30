"""AI 模型周度巡检与增量补训服务（stock-ai model-sync）

自动覆盖「自选股 ∪ 当前持仓」中的非指数标的：
    - missing：尚未训练 ML 模型（优先补齐）
    - expired：已有模型但超过 ai.model.expire_days（默认 30 天）
    - up_to_date：有效期内，跳过

训练完成后可选联动 MaintenanceService().run(apply=True) 自动清理被替代的旧版与孤儿模型。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import select

from app.config import PROJECT_ROOT, get_config
from app.db.database import session_scope
from app.models.portfolio import PortfolioRecord
from app.models.stock import Stock, is_index_code, normalize_stock_code
from app.services.maintenance_service import MaintenanceService

logger = logging.getLogger(__name__)


class ModelSyncService:
    """自选/持仓 ML 模型巡检与增量重训"""

    def __init__(
        self,
        config: Optional[dict] = None,
        scope: Optional[Callable] = None,
        predictor=None,
        maintenance: Optional[MaintenanceService] = None,
    ):
        self.cfg = config if config is not None else get_config()
        self._scope = scope
        self._predictor = predictor
        self._maintenance = maintenance

    @property
    def scope(self):
        return self._scope or session_scope

    @property
    def predictor(self):
        if self._predictor is None:
            from app.ai.predictor_service import PredictorService

            self._predictor = PredictorService()
        return self._predictor

    def _ml_dir(self) -> Path:
        raw = ((self.cfg.get("ai") or {}).get("model") or {}).get("save_dir", "./data/models")
        p = Path(raw)
        root = p if p.is_absolute() else (PROJECT_ROOT / p).resolve()
        return root / "ml"

    def _expire_days(self) -> int:
        return int(((self.cfg.get("ai") or {}).get("model") or {}).get("expire_days", 30) or 30)

    def active_targets(self) -> list[str]:
        """返回需要维护模型的非指数代码（自选股 ∪ 当前持仓）"""
        codes: set[str] = set()
        with self.scope() as s:
            for c in s.execute(select(Stock.code).where(Stock.is_watched.is_(True))).scalars().all():
                norm = normalize_stock_code(c)
                if not is_index_code(norm):
                    codes.add(norm)
            for c in s.execute(
                select(PortfolioRecord.stock_code).where(PortfolioRecord.quantity > 0)
            ).scalars().all():
                norm = normalize_stock_code(c)
                if not is_index_code(norm):
                    codes.add(norm)
        return sorted(codes)

    def plan(self, now: Optional[datetime] = None) -> dict:
        """只读扫描：列出缺失、超期与最新的活跃股票"""
        current = now or datetime.now()
        cutoff = current - timedelta(days=self._expire_days())
        ml_dir = self._ml_dir()
        active = self.active_targets()

        latest_mtime: dict[str, datetime] = {}
        if ml_dir.exists():
            for f in ml_dir.glob("*.joblib"):
                raw_code = f.stem.split("_")[0]
                try:
                    code = normalize_stock_code(raw_code)
                    mt = datetime.fromtimestamp(f.stat().st_mtime)
                except Exception:
                    continue
                if code not in latest_mtime or mt > latest_mtime[code]:
                    latest_mtime[code] = mt

        missing: list[str] = []
        expired: list[str] = []
        up_to_date: list[str] = []

        for code in active:
            mt = latest_mtime.get(code)
            if mt is None:
                missing.append(code)
            elif mt < cutoff:
                expired.append(code)
            else:
                up_to_date.append(code)

        return {
            "generated_at": current.isoformat(timespec="seconds"),
            "expire_days": self._expire_days(),
            "active_count": len(active),
            "missing": missing,
            "expired": expired,
            "up_to_date": up_to_date,
        }

    def sync(
        self,
        *,
        apply: bool = False,
        include_expired: bool = True,
        max_count: int = 0,
        run_gc: bool = True,
        use_dl: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        now: Optional[datetime] = None,
    ) -> dict:
        """执行增量补训（默认 dry-run；apply=True 时真正训练）"""
        plan = self.plan(now=now)
        queue = list(plan["missing"]) + (list(plan["expired"]) if include_expired else [])
        if max_count > 0:
            queue = queue[:max_count]

        if not apply:
            return {
                **plan,
                "dry_run": True,
                "queue": queue,
                "trained": [],
                "failed": [],
                "gc": None,
            }

        trained: list[dict] = []
        failed: list[dict] = []
        total = len(queue)

        for idx, code in enumerate(queue, 1):
            if progress_cb:
                progress_cb(idx - 1, total, f"正在训练 {code} ({idx}/{total})")
            try:
                res = self.predictor.train(code, use_dl=use_dl)
                ml = (res or {}).get("ml") or {}
                if not ml:
                    failed.append({"code": code, "error": "K 线数据不足或训练返回空"})
                else:
                    trained.append({
                        "code": code,
                        "rf_acc": round(float((ml.get("rf") or {}).get("accuracy") or 0), 4),
                        "xgb_acc": round(float((ml.get("xgb") or {}).get("accuracy") or 0), 4),
                    })
            except Exception as e:
                logger.warning(f"模型补训失败 {code}: {e}")
                failed.append({"code": code, "error": str(e)})
            if progress_cb:
                progress_cb(idx, total, f"已处理 {code} ({idx}/{total})")

        gc_result = None
        if run_gc:
            gc_svc = self._maintenance or MaintenanceService(config=self.cfg, scope=self.scope)
            gc_result = gc_svc.run(apply=True)

        return {
            **plan,
            "dry_run": False,
            "queue": queue,
            "trained": trained,
            "failed": failed,
            "gc": {
                "deleted_files": gc_result["deleted_files"],
                "deleted_bytes": gc_result["deleted_bytes"],
                "web_writes_rows": gc_result["web_writes_rows"],
            } if gc_result else None,
        }
