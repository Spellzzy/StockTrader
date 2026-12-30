"""本地存储巡检与清理服务（stock-ai gc）

默认只做只读预览（dry-run），显式传入 apply=True 才删除文件与旧记录：
    1. 模型文件（data/models/ml|dl）：
       - 始终清理同 (code, model_type) 下的旧历史版本（只保留最新 1 份）
       - 清理指数误训模型与孤儿模型（既不在自选股也不在当前持仓）
       - 可选清理超期未重训模型（include_expired=True）
       - 额外汇报「自选股缺模型」与「在用模型已过期」清单供排查
    2. K 线缓存（data/cache/kline）：清理超过 cache_days 天的旧缓存
    3. 定时任务按日日志（logs/*_YYYYMMDD.log）：清理超过 log_days 天的历史日志（保留 stock-ai.log）
    4. 幂等审计表（web_writes）：清理超过 web_writes_days 天的已完成记录
    5. 历史报告（data/reports）：默认不删（report_days=0），仅在显式指定 >0 时清理
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import delete, select

from app.config import PROJECT_ROOT, get_config, get_data_dir
from app.db.database import session_scope
from app.models.portfolio import PortfolioRecord
from app.models.stock import Stock, is_index_code, normalize_stock_code
from app.models.web_write import WebWriteRecord

logger = logging.getLogger(__name__)

_DATED_LOG_RE = re.compile(r"^[a-z_]+_\d{8}\.log$", re.IGNORECASE)
_ML_FILE_RE = re.compile(r"^([a-z]{2}[0-9A-Za-z]+)_(rf|xgb)_(\d{8})_.*\.joblib$", re.IGNORECASE)
_DL_FILE_RE = re.compile(r"^([a-z]{2}[0-9A-Za-z]+)_(lstm|transformer)(?:_scaler)?\.(pt|pth|joblib)$", re.IGNORECASE)


def _file_info(path: Path) -> dict:
    try:
        st = path.stat()
        return {"path": str(path), "name": path.name, "size": st.st_size}
    except OSError:
        return {"path": str(path), "name": path.name, "size": 0}


class MaintenanceService:
    """本地数据与模型巡检清理服务"""

    def __init__(
        self,
        config: Optional[dict] = None,
        scope: Optional[Callable] = None,
        log_dir: Optional[Path] = None,
        report_dir: Optional[Path] = None,
    ):
        self.cfg = config if config is not None else get_config()
        self._scope = scope
        self.log_dir = Path(log_dir) if log_dir is not None else (PROJECT_ROOT / "logs")
        self.report_dir = Path(report_dir) if report_dir is not None else (get_data_dir() / "reports")

    @property
    def scope(self):
        return self._scope or session_scope

    def _model_dir(self) -> Path:
        raw = ((self.cfg.get("ai") or {}).get("model") or {}).get("save_dir", "./data/models")
        p = Path(raw)
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

    def _cache_dir(self) -> Path:
        raw = (self.cfg.get("cache") or {}).get("dir", "./data/cache")
        p = Path(raw)
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

    def _expire_days(self) -> int:
        return int(((self.cfg.get("ai") or {}).get("model") or {}).get("expire_days", 30) or 30)

    def _active_codes(self) -> tuple[set[str], set[str]]:
        """返回 (自选股代码集合, 活跃关注代码集合=自选∪持仓)"""
        watched: set[str] = set()
        holdings: set[str] = set()
        try:
            with self.scope() as s:
                for code in s.execute(
                    select(Stock.code).where(Stock.is_watched.is_(True))
                ).scalars().all():
                    watched.add(normalize_stock_code(code))
                for code in s.execute(
                    select(PortfolioRecord.stock_code).where(PortfolioRecord.quantity > 0)
                ).scalars().all():
                    holdings.add(normalize_stock_code(code))
        except Exception as e:
            logger.warning(f"读取活跃自选/持仓失败，跳过孤儿模型判定: {e}")
        return watched, watched | holdings

    def _scan_models(self, now: datetime, include_expired: bool) -> dict:
        watched, active = self._active_codes()
        model_root = self._model_dir()
        ml_dir = model_root / "ml"
        dl_dir = model_root / "dl"
        expire_cutoff = now - timedelta(days=self._expire_days())

        to_delete: list[Path] = []
        orphan_files: list[Path] = []
        superseded_files: list[Path] = []
        expired_active: set[str] = set()
        covered_codes: set[str] = set()

        # ── ML 模型：先按 (code, model_type) 分组，识别旧版本与孤儿 ──
        if ml_dir.exists():
            groups: dict[tuple[str, str], list[Path]] = {}
            for f in sorted(ml_dir.glob("*.joblib")):
                m = _ML_FILE_RE.match(f.name)
                if m:
                    code = normalize_stock_code(m.group(1))
                    mtype = m.group(2).lower()
                else:
                    parts = f.stem.split("_")
                    code = normalize_stock_code(parts[0]) if parts else ""
                    mtype = parts[1].lower() if len(parts) > 1 else "unknown"
                groups.setdefault((code, mtype), []).append(f)

            for (code, _mtype), files in groups.items():
                files_sorted = sorted(files, key=lambda p: (p.stat().st_mtime, p.name))
                latest = files_sorted[-1]
                older = files_sorted[:-1]
                superseded_files.extend(older)

                is_orphan = is_index_code(code) or (bool(active) and code not in active)
                if is_orphan:
                    orphan_files.append(latest)
                    continue

                covered_codes.add(code)
                mtime = datetime.fromtimestamp(latest.stat().st_mtime)
                if mtime < expire_cutoff:
                    expired_active.add(code)
                    if include_expired:
                        to_delete.append(latest)

        # ── DL 模型 ──
        if dl_dir.exists():
            for f in sorted(dl_dir.iterdir()):
                if not f.is_file():
                    continue
                m = _DL_FILE_RE.match(f.name)
                if not m:
                    continue
                code = normalize_stock_code(m.group(1))
                is_orphan = is_index_code(code) or (bool(active) and code not in active)
                if is_orphan:
                    orphan_files.append(f)
                else:
                    covered_codes.add(code)
                    if include_expired and datetime.fromtimestamp(f.stat().st_mtime) < expire_cutoff:
                        to_delete.append(f)

        all_targets = list(dict.fromkeys([*superseded_files, *orphan_files, *to_delete]))
        missing_watched = sorted(
            c for c in watched if not is_index_code(c) and c not in covered_codes
        )
        return {
            "files": all_targets,
            "orphan_count": len(orphan_files),
            "superseded_count": len(superseded_files),
            "expired_deleted_count": len(to_delete),
            "expired_active_codes": sorted(expired_active),
            "missing_watched_codes": missing_watched,
        }

    def _scan_dir_older_than(
        self,
        directory: Path,
        days: int,
        now: datetime,
        predicate: Optional[Callable[[Path], bool]] = None,
    ) -> list[Path]:
        if days <= 0 or not directory.exists():
            return []
        cutoff = now - timedelta(days=days)
        targets: list[Path] = []
        for p in sorted(directory.iterdir()):
            if not p.is_file():
                continue
            if predicate and not predicate(p):
                continue
            try:
                if datetime.fromtimestamp(p.stat().st_mtime) < cutoff:
                    targets.append(p)
            except OSError:
                continue
        return targets

    def _cleanup_web_writes(self, days: int, now: datetime, apply: bool) -> int:
        if days <= 0:
            return 0
        cutoff = now - timedelta(days=days)
        try:
            with self.scope() as s:
                cond = (WebWriteRecord.status == "done") & (WebWriteRecord.updated_at < cutoff)
                rows = s.execute(select(WebWriteRecord.client_id).where(cond)).scalars().all()
                count = len(rows)
                if apply and count > 0:
                    s.execute(delete(WebWriteRecord).where(cond))
                return count
        except Exception as e:
            logger.warning(f"巡检 web_writes 失败: {e}")
            return 0

    def run(
        self,
        *,
        apply: bool = False,
        include_expired_models: bool = False,
        cache_days: int = 14,
        log_days: int = 30,
        web_writes_days: int = 30,
        report_days: int = 0,
        now: Optional[datetime] = None,
    ) -> dict:
        """执行巡检（默认 dry-run；apply=True 时实际删除）"""
        current = now or datetime.now()

        model_scan = self._scan_models(current, include_expired=include_expired_models)
        cache_files = self._scan_dir_older_than(
            self._cache_dir() / "kline",
            cache_days,
            current,
            predicate=lambda p: p.suffix == ".joblib",
        )
        log_files = self._scan_dir_older_than(
            self.log_dir,
            log_days,
            current,
            predicate=lambda p: bool(_DATED_LOG_RE.match(p.name)),
        )
        report_files = self._scan_dir_older_than(
            self.report_dir,
            report_days,
            current,
            predicate=lambda p: p.suffix in {".html", ".md", ".json"},
        )

        categories = {
            "models": {
                "count": len(model_scan["files"]),
                "bytes": sum(_file_info(p)["size"] for p in model_scan["files"]),
                "orphan_count": model_scan["orphan_count"],
                "superseded_count": model_scan["superseded_count"],
                "expired_deleted_count": model_scan["expired_deleted_count"],
                "items": [_file_info(p) for p in model_scan["files"]],
            },
            "cache": {
                "count": len(cache_files),
                "bytes": sum(_file_info(p)["size"] for p in cache_files),
                "items": [_file_info(p) for p in cache_files],
            },
            "logs": {
                "count": len(log_files),
                "bytes": sum(_file_info(p)["size"] for p in log_files),
                "items": [_file_info(p) for p in log_files],
            },
            "reports": {
                "count": len(report_files),
                "bytes": sum(_file_info(p)["size"] for p in report_files),
                "items": [_file_info(p) for p in report_files],
            },
        }

        deleted_files = 0
        deleted_bytes = 0
        if apply:
            for p in [*model_scan["files"], *cache_files, *log_files, *report_files]:
                try:
                    sz = p.stat().st_size if p.exists() else 0
                    p.unlink(missing_ok=True)
                    deleted_files += 1
                    deleted_bytes += sz
                except OSError as e:
                    logger.warning(f"删除文件失败 {p}: {e}")

        web_writes_count = self._cleanup_web_writes(web_writes_days, current, apply=apply)

        total_files = sum(c["count"] for c in categories.values())
        total_bytes = sum(c["bytes"] for c in categories.values())

        return {
            "dry_run": not apply,
            "generated_at": current.isoformat(timespec="seconds"),
            "categories": categories,
            "web_writes_rows": web_writes_count,
            "total_files": total_files,
            "total_bytes": total_bytes,
            "deleted_files": deleted_files if apply else 0,
            "deleted_bytes": deleted_bytes if apply else 0,
            "expired_active_models": model_scan["expired_active_codes"],
            "missing_watched_models": model_scan["missing_watched_codes"],
        }
