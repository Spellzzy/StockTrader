"""全局配置管理

配置优先级（后者覆盖前者）:
    DEFAULT_CONFIG < config.yaml < 项目根目录 .env < 进程环境变量

环境变量规则:
    前缀 STOCK_AI_，用双下划线分隔层级，段名与键名大小写不敏感。
    例: STOCK_AI_AI__LLM__API_KEY        → ai.llm.api_key
        STOCK_AI_NOTIFICATION__CHANNELS__PUSHPLUS__TOKEN → notification.channels.pushplus.token
    推荐用 .env 或环境变量存放密钥，避免写入 config.yaml。
    .env 只在对应变量未由进程/系统设置时生效，不覆盖真实环境变量。
    值会尝试解析为 bool / int / float，失败则保留字符串。
"""

import copy
import os
import yaml
from pathlib import Path
from typing import Any, Optional

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent.resolve()

ENV_PREFIX = "STOCK_AI_"
ENV_SEPARATOR = "__"

# 默认配置
DEFAULT_CONFIG = {
    "data_dir": "./data",
    "database": {
        "path": "./data/stock_trader.db",
    },
    "stock_data": {
        "bin_path": "stock-data",
    },
    "color_scheme": "red_up",  # red_up=红涨绿跌(A股) / green_up=绿涨红跌(美股)
    "market": {
        "default": "A",
    },
    "cache": {
        "enabled": True,
        "dir": "./data/cache",
        "expire_minutes": 30,
    },
    "visualization": {
        "default_backend": "matplotlib",
        "theme": "dark",
        "save_dir": "./data/charts",
    },
    "fees": {
        "commission_rate": 0.0003,   # 佣金费率 万3
        "min_commission": 5.0,       # 单笔最低佣金
        "stamp_tax_rate": 0.001,     # 印花税 千1（仅 A 股卖出）
    },
    "backtest": {
        "fill_mode": "next_open",    # next_open=信号次日开盘成交 / close=信号当日收盘成交(含前视偏差)
        "slippage": 0.0,             # 滑点比例
    },
    "alerts": {
        "cooldown_minutes": 30,      # 可重复触发的预警冷却时间（0=每轮都推）
    },
    "features": {
        # 订单执行层已实现但暂不开放；设为 true 才会在 CLI 挂载 stock-ai order
        "order_enabled": False,
    },
    "strategies": {
        # 自定义策略目录：放入继承 BaseStrategy 的 .py 文件即自动注册
        "enabled": True,
        "dir": "./strategies",
    },
    "daily_pick": {
        # 每日全A摘选 Top N + 次日表现复盘；板块剔除在这里固定，不受 Web 手动扫描影响
        "top_n": 5,
        "exclude_star": True,
        "exclude_gem": True,
        "pool": "all_a",
        "candidate_limit": 600,
        # am=11:30 午盘版（锁定快照价）/ pm=15:30 收盘版；命令行 --slot 可覆盖
        "slot": "pm",
        # 复盘日的收盘价要等这个时刻之后才算定稿，11:30 的运行不会用盘中价冒充收盘价
        "review_after": "15:00",
    },
    "web": {
        "host": "127.0.0.1",   # 只绑本机，不暴露局域网
        "port": 8765,
        "open_browser": True,
        "allowed_hosts": [],   # 额外放行的 Host（默认只放行本机地址，防 DNS rebinding）
    },
    "broker": {
        "enabled": False,            # kill switch：默认拒绝真实提交，只出草稿
        "name": "manual",            # manual（人工确认）/ paper
        "draft_dir": "./data/orders",
    },
    "risk": {
        "whitelist": [],             # 空 = 不限制
        "max_order_amount": 50000.0,      # 单笔上限（元）
        "max_daily_amount": 100000.0,     # 单日累计上限（元）
        "max_positions": 10,              # 最大持仓只数
        "max_position_ratio": 0.3,        # 单票占总资产上限
        "timeout_minutes": 30,            # 未成交超时撤单
        "require_confirmation": True,     # 真实下单必须人工二次确认
    },
    "ai": {
        "quality": {
            # 三分类随机基线 1/3；模型准确率低于它时降权且不给强信号
            "random_baseline": 0.3333,
            "weak_model_weight": 0.25,  # 弱模型权重打折系数
        },
        "llm": {
            "provider": "openai",
            "api_key": "",
            "model": "gpt-4o",
        },
        "model": {
            "save_dir": "./data/models",
            "expire_days": 30,  # 模型过期天数（过期只告警，不阻止使用）
        },
    },
}


def _coerce_env_value(raw: str) -> Any:
    """把环境变量字符串转成 bool / int / float，失败则保留原字符串"""
    lowered = raw.strip().lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered in ("none", "null", ""):
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


def _set_nested(config: dict, path: list[str], value: Any):
    """按路径写入嵌套字典，缺失的中间层自动创建"""
    node = config
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[path[-1]] = value


def _match_key(node: dict, wanted: str) -> Optional[str]:
    """在字典中按大小写不敏感查找键，返回真实键名"""
    if wanted in node:
        return wanted
    lowered = wanted.lower()
    for key in node:
        if isinstance(key, str) and key.lower() == lowered:
            return key
    return None


def _apply_env_overrides(config: dict):
    """应用 STOCK_AI_* 环境变量覆盖（优先级最高）"""
    for env_key, raw_value in os.environ.items():
        if not env_key.startswith(ENV_PREFIX):
            continue

        parts = [p for p in env_key[len(ENV_PREFIX):].split(ENV_SEPARATOR) if p]
        if not parts:
            continue

        # 逐层解析出真实键名（大小写不敏感）
        path: list[str] = []
        node = config
        for part in parts:
            real_key = _match_key(node, part) if isinstance(node, dict) else None
            if real_key is None:
                real_key = part.lower()
            path.append(real_key)
            if isinstance(node, dict) and real_key in node:
                node = node[real_key]

        _set_nested(config, path, _coerce_env_value(raw_value))


def _load_dotenv() -> None:
    """读取项目根目录 .env；只填未被真实环境变量占用的键。"""
    path = PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip().strip("'\""))


def load_config() -> dict:
    """加载配置：默认值 → config.yaml → .env → 进程环境变量"""
    config_path = PROJECT_ROOT / "config.yaml"
    # 必须深拷贝：否则对返回值的合并/路径转换会污染模块级 DEFAULT_CONFIG
    config = copy.deepcopy(DEFAULT_CONFIG)

    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            user_config = yaml.safe_load(f)
            if user_config:
                _deep_merge(config, user_config)

    _load_dotenv()
    _apply_env_overrides(config)

    # 将相对路径转为绝对路径
    config["data_dir"] = str(_resolve_project_path(config.get("data_dir", "./data")))
    config["database"]["path"] = str(
        _resolve_project_path(config["database"]["path"])
    )
    config["cache"]["dir"] = str(_resolve_project_path(config["cache"]["dir"]))
    config["visualization"]["save_dir"] = str(
        _resolve_project_path(config["visualization"]["save_dir"])
    )
    config["ai"]["model"]["save_dir"] = str(
        _resolve_project_path(config["ai"]["model"]["save_dir"])
    )
    config["broker"]["draft_dir"] = str(
        _resolve_project_path(config["broker"]["draft_dir"])
    )

    return config


def _resolve_project_path(raw: str | Path) -> Path:
    """相对路径按项目根目录解析，避免受进程当前工作目录（CWD）影响"""
    path = Path(raw)
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _deep_merge(base: dict, override: dict):
    """深度合并字典"""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


# 全局配置单例
_config = None


def get_config() -> dict:
    """获取全局配置（懒加载单例）"""
    global _config
    if _config is None:
        _config = load_config()
    return _config


def get_fee_model():
    """获取费率模型（交易录入与回测共用）"""
    from app.domain.fees import FeeModel

    return FeeModel.from_config(get_config())


def get_db_path() -> str:
    """获取数据库路径"""
    return get_config()["database"]["path"]


def get_data_dir() -> Path:
    """获取本地数据目录绝对路径（始终锚定项目根目录）"""
    return _resolve_project_path(get_config().get("data_dir", "./data"))


def get_stock_data_bin() -> str:
    """获取 stock-data 可执行文件路径"""
    return get_config()["stock_data"]["bin_path"]
