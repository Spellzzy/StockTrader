"""环境自检与上手引导

`stock-ai doctor` 与 Web 总览「下一步建议」共用这一份逻辑，避免两套口径。
只做只读检查：不写数据库、不发起行情请求、不要求任何外部服务在线。
"""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

from app.config import PROJECT_ROOT, get_config, get_db_path

OK = "ok"
WARN = "warn"
FAIL = "fail"
INFO = "info"

STATUS_ICON = {OK: "✅", WARN: "⚠️", FAIL: "❌", INFO: "ℹ️"}
_REPORT_SUFFIXES = {".html", ".md", ".json"}


def _item(id: str, name: str, status: str, message: str, fix: str = "") -> dict:
    return {
        "id": id,
        "name": name,
        "status": status,
        "message": message,
        "fix": fix,
        "icon": STATUS_ICON.get(status, ""),
    }


def _check_config_file(cfg: dict) -> dict:
    path = PROJECT_ROOT / "config.yaml"
    if path.exists():
        return _item("config_file", "配置文件", OK, "config.yaml 已存在")
    return _item(
        "config_file", "配置文件", WARN,
        "未找到 config.yaml，当前使用内置默认配置",
        "cp config.yaml.example config.yaml",
    )


def _check_stock_data(cfg: dict) -> dict:
    bin_path = str(cfg.get("stock_data", {}).get("bin_path") or "stock-data")
    candidate = Path(bin_path)
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate

    found = str(candidate) if candidate.is_file() else None
    if not found and not any(sep in bin_path for sep in ("/", "\\")):
        found = shutil.which(bin_path)

    if found:
        return _item("stock_data", "行情数据源", OK, f"stock-data 可用：{found}（仅校验文件，未验证网络）")
    return _item(
        "stock_data", "行情数据源", WARN,
        f"找不到 stock-data（配置为 {bin_path}），行情/预测/回测类功能不可用",
        "安装 stock-data 后，把 config.yaml → stock_data.bin_path 改成实际路径",
    )


def _check_database(cfg: dict) -> list[dict]:
    """数据库 + Alembic 版本标记（两个独立检查项）"""
    db_path = Path(get_db_path())
    if not db_path.exists():
        return [
            _item("database", "数据库", WARN, "数据库尚未创建", "运行 stock-ai init"),
            _item("migration", "迁移版本", INFO, "数据库尚未创建，跳过检查"),
        ]

    try:
        from sqlalchemy import inspect, text

        from app.db.database import get_engine

        engine = get_engine()
        tables = set(inspect(engine).get_table_names())
        required = {"trades", "stocks", "portfolio", "alerts"}
        missing = sorted(required - tables)
        if missing:
            return [
                _item("database", "数据库", FAIL, f"缺少数据表：{', '.join(missing)}", "运行 stock-ai init"),
                _item("migration", "迁移版本", INFO, "数据表不完整，跳过检查"),
            ]

        db_item = _item("database", "数据库", OK, f"已就绪：{db_path.name}")
        if "alembic_version" not in tables:
            return [
                db_item,
                _item(
                    "migration", "迁移版本", WARN,
                    "数据库未标记 Alembic 版本，升级后可能出现字段缺失",
                    "已有数据库：pip install alembic && alembic stamp head；新库：alembic upgrade head",
                ),
            ]

        with engine.connect() as conn:
            version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        if not version:
            return [
                db_item,
                _item("migration", "迁移版本", WARN, "alembic_version 为空", "alembic stamp head"),
            ]
        return [db_item, _item("migration", "迁移版本", OK, f"当前版本 {str(version)[:12]}")]
    except Exception as e:
        return [
            _item("database", "数据库", FAIL, f"无法读取：{type(e).__name__}: {e}", "检查 data/ 目录权限与 logs/stock-ai.log"),
            _item("migration", "迁移版本", INFO, "数据库不可读，跳过检查"),
        ]


def _check_holidays(cfg: dict, today: date | None = None) -> dict:
    """检查休市日历是否覆盖当年（12 月同时检查次年，防止跨年误判交易日）"""
    today = today or date.today()
    holidays = (cfg.get("market") or {}).get("holidays") or []
    years: set[int] = set()
    for raw in holidays:
        text = str(raw).strip()[:4]
        if text.isdigit():
            years.add(int(text))

    required = [today.year]
    if today.month == 12:
        required.append(today.year + 1)
    missing = [y for y in required if y not in years]
    if missing:
        miss_text = "、".join(f"{y} 年" for y in missing)
        return _item(
            "holidays", "休市日历", WARN,
            f"market.holidays 未包含 {miss_text}休市安排，法定节假日可能被误判为交易日",
            "参考 config.yaml.example → market.holidays 补充对应年份休市日",
        )
    covered = " / ".join(str(y) for y in sorted(years))
    return _item("holidays", "休市日历", OK, f"已覆盖 {covered} 年（共 {len(holidays)} 个工作日休市日）")


def _check_optional(cfg: dict) -> list[dict]:
    """可选能力：缺失只提示，不影响可用性判断"""
    llm = cfg.get("ai", {}).get("llm", {}) or {}
    provider = str(llm.get("provider") or "")
    if provider.lower() == "ollama":
        llm_item = _item("llm_key", "LLM 密钥", OK, "Ollama 本地模式，无需 API Key")
    elif llm.get("api_key"):
        llm_item = _item("llm_key", "LLM 密钥", OK, f"已配置 {provider or 'LLM'} 密钥")
    else:
        llm_item = _item(
            "llm_key", "LLM 密钥", INFO,
            "未配置 API Key，仅「LLM 深度分析」不可用",
            "在 .env 写 STOCK_AI_AI__LLM__API_KEY，或改用 provider: ollama",
        )

    channels = cfg.get("notification", {}).get("channels", {}) or {}
    active = [name for name, value in channels.items() if isinstance(value, dict) and value.get("enabled")]
    if active:
        push_item = _item("push", "消息推送", OK, f"已启用 {len(active)} 个渠道：{', '.join(active)}")
    else:
        push_item = _item(
            "push", "消息推送", INFO,
            "7 个推送渠道均未启用，不影响本地使用",
            "需要推送时编辑 config.yaml → notification.channels",
        )
    return [llm_item, push_item]


def collect_data_state(cfg: dict | None = None) -> dict:
    """统计「用到哪一步了」，空库时全部为 0，任何异常都不向外抛"""
    cfg = cfg or get_config()
    state = {"watchlist": 0, "trades": 0, "alerts": 0, "reports": 0, "models": 0}

    if Path(get_db_path()).exists():
        try:
            from sqlalchemy import func, select

            from app.db.database import session_scope
            from app.models.alert import Alert
            from app.models.stock import Stock
            from app.models.trade import Trade

            with session_scope() as session:
                state["watchlist"] = int(session.execute(
                    select(func.count()).select_from(Stock).where(Stock.is_watched.is_(True))
                ).scalar_one() or 0)
                state["trades"] = int(session.execute(
                    select(func.count()).select_from(Trade)
                ).scalar_one() or 0)
                state["alerts"] = int(session.execute(
                    select(func.count()).select_from(Alert).where(Alert.is_active.is_(True))
                ).scalar_one() or 0)
        except Exception:
            pass

    try:
        report_dir = PROJECT_ROOT / "data" / "reports"
        if report_dir.exists():
            state["reports"] = sum(
                1 for p in report_dir.iterdir()
                if p.is_file() and p.suffix in _REPORT_SUFFIXES
            )
        model_dir = Path(cfg.get("ai", {}).get("model", {}).get("save_dir", "./data/models")) / "ml"
        if model_dir.exists():
            state["models"] = len(list(model_dir.glob("*.joblib")))
    except Exception:
        pass
    return state


def _step(id: str, title: str, why: str, cmd: str = "", tab: str = "", optional: bool = False) -> dict:
    return {"id": id, "title": title, "why": why, "cmd": cmd, "tab": tab, "optional": optional}


def build_steps(checks: list[dict], state: dict) -> list[dict]:
    """按用户旅程排序：先环境，再数据，最后进阶能力"""
    by_id = {c["id"]: c for c in checks}
    steps: list[dict] = []

    if by_id.get("config_file", {}).get("status") == WARN:
        steps.append(_step(
            "config", "复制一份配置文件",
            "默认配置能跑，但没法改数据源、费率和密钥",
            "cp config.yaml.example config.yaml", "settings",
        ))
    if by_id.get("stock_data", {}).get("status") == WARN:
        steps.append(_step(
            "stock_data", "配置行情数据源",
            "行情、预测、回测都依赖 stock-data；记录交易和统计不依赖它",
            "编辑 config.yaml → stock_data.bin_path", "settings",
        ))
    if by_id.get("migration", {}).get("status") == WARN:
        steps.append(_step(
            "migration", "标记数据库迁移版本",
            "升级后旧库缺版本标记，可能在运行时缺字段",
            "pip install alembic && alembic stamp head", "settings",
        ))
    if not state.get("watchlist"):
        steps.append(_step(
            "watchlist", "添加第一只自选股",
            "自选股是行情、日报、扫描的起点",
            "stock-ai star sh600519", "market",
        ))
    if not state.get("trades"):
        steps.append(_step(
            "trades", "录入第一笔交易",
            "有交易记录后，统计、持仓和复盘才有内容",
            "stock-ai buy sh600519 1465.75 100", "write",
        ))
    if not state.get("reports"):
        steps.append(_step(
            "reports", "生成第一份智能日报",
            "日报会汇总持仓、自选、摘选与参考价，是最省事的每日入口",
            "stock-ai digest-preview", "reports",
        ))
    if not state.get("models"):
        steps.append(_step(
            "models", "训练 AI 模型（可选）",
            "只影响 AI 预测；刚上手可以先跳过",
            "stock-ai train-ai sh600519", "predict", optional=True,
        ))
    return steps


def run_checks() -> dict:
    """完整自检结果（CLI 用）"""
    cfg = get_config()
    checks = [
        _check_config_file(cfg),
        _check_stock_data(cfg),
        *_check_database(cfg),
        _check_holidays(cfg),
        *_check_optional(cfg),
    ]
    state = collect_data_state(cfg)
    return {
        "ready": not any(c["status"] == FAIL for c in checks),
        "checks": checks,
        "data": state,
        "steps": build_steps(checks, state),
    }


def get_onboarding() -> dict:
    """Web 总览「下一步建议」用的精简结果"""
    result = run_checks()
    pending = [s for s in result["steps"] if not s.get("optional")]
    return {
        "ready": result["ready"],
        "pending": len(pending),
        "steps": pending,
        "data": result["data"],
    }
