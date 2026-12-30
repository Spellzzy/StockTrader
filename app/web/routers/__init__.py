"""Web API 分域路由包"""

from app.web.routers.analysis import router as analysis_router
from app.web.routers.backtest import router as backtest_router
from app.web.routers.lab import router as lab_router
from app.web.routers.market import router as market_router
from app.web.routers.overview import router as overview_router
from app.web.routers.pick_strategy import router as pick_strategy_router
from app.web.routers.predict import router as predict_router
from app.web.routers.scan import router as scan_router
from app.web.routers.trading import router as trading_router

ALL_ROUTERS = (
    overview_router,
    market_router,
    analysis_router,
    backtest_router,
    lab_router,
    trading_router,
    scan_router,
    pick_strategy_router,
    predict_router,
)

__all__ = ["ALL_ROUTERS"]
