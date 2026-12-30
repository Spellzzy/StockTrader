"""AI 预测、模型训练准备与今日目标最高价路由"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool

from app.config import get_config
from app.web.common import WriteBase, ok, run_write

router = APIRouter(tags=["predict"])


class TrainStartWrite(WriteBase):
    code: str = ""
    use_dl: bool = False


@router.get("/api/predict")
async def predict(
    code: str = Query(...),
    dl: bool = Query(False),
) -> dict:
    from app.ai.predictor_service import PredictorService

    def collect():
        # auto_train 固定 False：Web 侧绝不隐式训练模型
        return PredictorService().predict(code, use_dl=dl, auto_train=False)

    return ok(await run_in_threadpool(collect))


@router.get("/api/forecast/high")
async def forecast_high(code: str = Query(..., min_length=4)) -> dict:
    """今日目标最高价（统计分位数区间 + 触及概率 + walk-forward 回测质量）"""
    from app.services.high_forecast_service import HighForecastService

    def collect():
        return HighForecastService().forecast(code)

    try:
        return ok(await run_in_threadpool(collect))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/predict/train")
async def predict_train(req: TrainStartWrite) -> dict:
    """后台训练缺失的预测模型（confirm + 幂等），立即返回 task_id"""
    from app.web.train_tasks import TRAIN_TASKS

    def execute():
        return TRAIN_TASKS.start(code=req.code, use_dl=req.use_dl)

    return await run_write(req, "predict-train", execute)


@router.get("/api/predict/train/status")
async def predict_train_status(task_id: str = "") -> dict:
    from app.web.train_tasks import TRAIN_TASKS

    task = TRAIN_TASKS.get(task_id) if task_id else TRAIN_TASKS.current()
    return ok({"task": task})


@router.get("/api/predict/model-status")
async def predict_model_status(code: str = Query(..., min_length=1)) -> dict:
    """预检查该股票是否已有可用模型（Web 页面据此显示「准备模型」按钮）"""
    from app.models.stock import is_index_code, normalize_stock_code
    from app.web.train_tasks import TRAIN_TASKS

    try:
        norm_code = normalize_stock_code(code.strip())
    except Exception:
        raise HTTPException(status_code=400, detail="无效的股票代码")

    model_dir = Path(
        (get_config().get("ai", {}) or {}).get("model", {}).get(
            "save_dir", "./data/models"
        )
    ) / "ml"
    files = sorted(model_dir.glob(f"{norm_code}_*.joblib")) if model_dir.exists() else []

    current = TRAIN_TASKS.current()
    training = bool(
        current and current["code"] == norm_code and current["status"] == "running"
    )
    return ok({
        "code": norm_code,
        "ready": bool(files),
        "models": [f.name for f in files[-6:]],
        "can_train": not is_index_code(norm_code),
        "training": training,
        "task_id": current["id"] if training else None,
    })
