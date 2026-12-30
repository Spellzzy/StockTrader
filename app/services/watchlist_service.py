"""自选股/收藏列表服务"""

from typing import List, Optional
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import managed_session
from app.models.stock import Stock, normalize_stock_code


class WatchlistService:
    """自选股管理服务

    基于 Stock 模型的 is_watched 字段来管理收藏列表。
    """

    def __init__(self, session: Optional[Session] = None):
        self._external_session = session

    def _session_ctx(self):
        return managed_session(self._external_session)

    # ==================== 添加收藏 ====================

    def add_watch(self, stock_code: str, note: str = "") -> Stock:
        """添加自选股

        Args:
            stock_code: 股票代码 (如 600519 或 sh600519，自动补全前缀)
            note: 关注备注/理由

        Returns:
            Stock 对象
        """
        stock_code = normalize_stock_code(stock_code)

        # 先检查是否已存在；不存在时先在会话外查名称，避免网络 I/O 期间占用写锁
        with self._session_ctx() as session:
            exists = session.execute(
                select(Stock.code).where(Stock.code == stock_code)
            ).scalar_one_or_none()

        fetched_name = ""
        if not exists:
            try:
                from app.data.stock_data_client import StockDataClient
                client = StockDataClient()
                quote_data = client.quote(stock_code)
                fetched_name = quote_data.get(stock_code, {}).get("name", "")
            except Exception:
                pass

        with self._session_ctx() as session:
            stock = session.execute(
                select(Stock).where(Stock.code == stock_code)
            ).scalar_one_or_none()

            if stock:
                stock.is_watched = True
                if note:
                    stock.watch_note = note
                stock.updated_at = datetime.now()
            else:
                stock = Stock(
                    code=stock_code,
                    name=fetched_name,
                    market=Stock.parse_market(stock_code),
                    is_watched=True,
                    watch_note=note or None,
                )
                session.add(stock)

            session.commit()
            session.refresh(stock)
            return stock

    # ==================== 删除收藏 ====================

    def remove_watch(self, stock_code: str) -> bool:
        """取消收藏

        Args:
            stock_code: 股票代码

        Returns:
            是否成功取消
        """
        stock_code = normalize_stock_code(stock_code)

        with self._session_ctx() as session:
            stock = session.execute(
                select(Stock).where(Stock.code == stock_code)
            ).scalar_one_or_none()

            if not stock:
                return False

            stock.is_watched = False
            stock.updated_at = datetime.now()
            session.commit()
            return True

    # ==================== 查询收藏列表 ====================

    def list_watched(self) -> List[Stock]:
        """获取所有自选股

        Returns:
            自选股列表
        """
        with self._session_ctx() as session:
            result = session.execute(
                select(Stock)
                .where(Stock.is_watched == True)
                .order_by(Stock.updated_at.desc())
            )
            return list(result.scalars().all())

    # ==================== 带行情的收藏列表 ====================

    def list_watched_with_quote(self) -> List[dict]:
        """获取自选股列表及实时行情

        Returns:
            带行情数据的自选股列表
        """
        stocks = self.list_watched()
        if not stocks:
            return []

        # 批量查询行情
        codes = [s.code for s in stocks]
        quotes = {}
        try:
            from app.data.stock_data_client import StockDataClient
            client = StockDataClient()
            quotes = client.quote(*codes)
        except Exception:
            pass

        missing_names: dict[str, str] = {}
        result = []
        for s in stocks:
            q = quotes.get(s.code, {})
            # 如果名称为空，从行情数据补充
            name = s.name or q.get("name", "")
            if not s.name and name:
                missing_names[s.code] = name

            result.append({
                "code": s.code,
                "name": name,
                "market": s.market,
                "note": s.watch_note or "",
                "price": q.get("price", 0),
                "change": q.get("change", 0),
                "change_percent": q.get("change_percent", 0),
                "open": q.get("open", 0),
                "high": q.get("high", 0),
                "low": q.get("low", 0),
                "volume": q.get("volume", 0),
                "turnover": q.get("turnover", 0),
                "pe_ratio": q.get("pe_ratio", 0),
                "added_at": s.updated_at,
            })

        if missing_names:
            try:
                with self._session_ctx() as session:
                    rows = session.execute(
                        select(Stock).where(Stock.code.in_(list(missing_names)))
                    ).scalars().all()
                    for row in rows:
                        if not row.name and row.code in missing_names:
                            row.name = missing_names[row.code]
                    session.commit()
            except Exception:
                pass

        return result

    # ==================== 更新备注 ====================

    def update_note(self, stock_code: str, note: str) -> bool:
        """更新自选股备注

        Args:
            stock_code: 股票代码
            note: 新备注

        Returns:
            是否成功
        """
        stock_code = normalize_stock_code(stock_code)

        with self._session_ctx() as session:
            stock = session.execute(
                select(Stock).where(Stock.code == stock_code, Stock.is_watched == True)
            ).scalar_one_or_none()

            if not stock:
                return False

            stock.watch_note = note
            stock.updated_at = datetime.now()
            session.commit()
            return True
