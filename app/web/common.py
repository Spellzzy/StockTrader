"""Web API 公共工具：序列化归一化、统一响应包装与受保护写操作"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _plain(value: Any) -> Any:
    """递归转成纯 Python 类型

    pandas / SQLAlchemy 会产出 numpy.int64、Timestamp、Decimal，
    FastAPI 的 Pydantic 序列化器遇到这些会直接 500。
    """
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, np.generic):
        return _plain(value.item())
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.ndarray):
        return [_plain(v) for v in value.tolist()]
    return str(value)


def ok(data: Any) -> dict:
    """统一成功响应，数据先归一化保证可序列化"""
    return {"ok": True, "data": _plain(data)}


def _safe(fn: Callable, default: Any = None, *args, **kwargs) -> Any:
    """单块数据失败不影响其它块"""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        logger.warning(f"数据块生成失败，已跳过: {e}")
        return default


def df_records(df: pd.DataFrame) -> list[dict]:
    """DataFrame → JSON 安全的 records（日期转字符串、NaN 转 None）"""
    if df is None or df.empty:
        return []
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].dt.strftime("%Y-%m-%d")
    out = out.astype(object).where(pd.notnull(out), None)
    return out.to_dict(orient="records")


def _safe_error_detail(exc: Exception) -> str:
    """给前端一句可诊断但不泄露密钥的异常摘要"""
    text = f"{type(exc).__name__}: {exc}"
    text = re.sub(
        r"(?i)(token|secret|password|api[_-]?key)([\"']?\s*[:=]\s*)([^\s,;]+)",
        r"\1\2***",
        text,
    )
    return text[:240]


class WriteBase(BaseModel):
    confirm: bool = False
    client_id: str = Field(..., min_length=8, max_length=64)


async def run_write(req: WriteBase, endpoint: str, fn: Callable[[], Any]) -> dict:
    """统一写操作守卫入口（confirm + web_writes 幂等）"""
    import app.web.api as api_mod
    from app.web.writes import WriteConflict, WriteRejected, execute_write

    def collect():
        return execute_write(
            client_id=req.client_id,
            endpoint=endpoint,
            payload=req.model_dump(),
            fn=fn,
            scope=api_mod.WRITE_SCOPE,
        )

    try:
        return ok(await run_in_threadpool(collect))
    except WriteRejected as e:
        raise HTTPException(status_code=400, detail=str(e))
    except WriteConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
