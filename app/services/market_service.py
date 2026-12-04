"""行情数据服务 - 封装 stock-data 为业务友好的接口"""

import pandas as pd

from app.data.market_cache import KlineCache
from app.data.stock_data_client import StockDataClient
from app.models.stock import normalize_stock_code


class MarketService:
    """行情数据服务"""

    def __init__(self, cache: KlineCache | None = None):
        self.client = StockDataClient()
        # 缓存缺省从配置读取；显式传 None 以外的值可注入（测试/关闭缓存）
        self.cache = cache if cache is not None else KlineCache.from_config()

    def search(self, keyword: str) -> str:
        """搜索股票"""
        return self.client.search(keyword)

    def get_quote(self, *codes: str) -> dict:
        """获取实时行情"""
        codes = tuple(normalize_stock_code(c) for c in codes)
        return self.client.quote(*codes)

    @staticmethod
    def _covers(df: pd.DataFrame, min_date: str | None) -> bool:
        """缓存是否覆盖 min_date（含）；未指定时只要求缓存本身可读"""
        if not min_date:
            return True
        if "date" not in df.columns or df.empty:
            return False
        try:
            return pd.to_datetime(df["date"].max()).strftime("%Y-%m-%d") >= min_date
        except (TypeError, ValueError):
            return False

    def get_kline_df(
        self,
        code: str,
        period: str = "day",
        count: int = 60,
        adjust: str = "qfq",
        min_date: str | None = None,
    ) -> pd.DataFrame:
        """获取K线数据并转为 DataFrame

        Args:
            code: 股票代码
            period: K线周期
            count: 数量
            adjust: 复权类型
            min_date: 缓存最后一根 K 线早于该日期时视为未命中，强制重新拉取。
                      复盘需要拿到复盘日那根 K 线，不能只读昨天的缓存。

        Returns:
            包含 date, open, close, high, low, volume, amount, turnover 的 DataFrame
        """
        code = normalize_stock_code(code)

        cached = self.cache.get(code, period, adjust)
        if cached is not None and len(cached) >= count and self._covers(cached, min_date):
            return cached.tail(count).reset_index(drop=True)

        data = self.client.kline(code, period, count, adjust)

        # 解析 data.nodes 结构
        nodes = []
        if isinstance(data, dict):
            # 尝试不同的数据结构
            if "data" in data and isinstance(data["data"], dict):
                inner = data["data"]
                if "nodes" in inner:
                    nodes = inner["nodes"]
                else:
                    # 可能直接是 {code: {day: [...]}} 的旧结构
                    for key in inner:
                        if isinstance(inner[key], dict):
                            for period_key in inner[key]:
                                if isinstance(inner[key][period_key], list):
                                    nodes = inner[key][period_key]
                                    break
                        elif isinstance(inner[key], list):
                            nodes = inner[key]
                            break
            elif "nodes" in data:
                nodes = data["nodes"]

        if not nodes:
            return pd.DataFrame()

        # 构建 DataFrame
        rows = []
        for node in nodes:
            if isinstance(node, dict):
                rows.append({
                    "date": node.get("date", ""),
                    "open": float(node.get("open", 0)),
                    "close": float(node.get("last", node.get("close", 0))),
                    "high": float(node.get("high", 0)),
                    "low": float(node.get("low", 0)),
                    "volume": float(node.get("volume", 0)),
                    "amount": float(node.get("amount", 0)),
                    "turnover": float(node.get("exchange", 0)),
                })
            elif isinstance(node, list) and len(node) >= 6:
                rows.append({
                    "date": str(node[0]),
                    "open": float(node[1]),
                    "close": float(node[2]),
                    "high": float(node[3]),
                    "low": float(node[4]),
                    "volume": float(node[5]),
                    "amount": float(node[6]) if len(node) > 6 else 0,
                    "turnover": float(node[7]) if len(node) > 7 else 0,
                })

        df = pd.DataFrame(rows)
        if not df.empty and "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"])
            df = df.sort_values("date").reset_index(drop=True)
            self.cache.put(df, code, period, adjust)

        return df

    def get_minute_df(self, code: str) -> pd.DataFrame:
        """获取分时数据转为 DataFrame"""
        code = normalize_stock_code(code)
        data = self.client.minute(code)
        # 根据实际返回结构解析
        return pd.DataFrame(data) if isinstance(data, list) else pd.DataFrame()

    def get_finance(self, code: str, report_type: str = "summary", count: int = 4) -> dict:
        """获取财务数据"""
        code = normalize_stock_code(code)
        return self.client.finance(code, report_type, count)

    def get_profile(self, code: str) -> dict:
        """获取公司简况"""
        code = normalize_stock_code(code)
        return self.client.profile(code)

    def get_fund_flow(self, code: str, days: int = 20) -> dict:
        """获取资金流向（自动判断市场）"""
        code = normalize_stock_code(code)
        if code.startswith("hk"):
            return self.client.hkfund(code, "day", days)
        else:
            return self.client.asfund(code, "historyFundFlow", days)

    def get_news(self, code: str, page: int = 1, size: int = 20) -> dict:
        """获取新闻"""
        code = normalize_stock_code(code)
        return self.client.news(code, page, size, news_type=3)

    def get_rating(self, code: str) -> dict:
        """获取机构评级"""
        code = normalize_stock_code(code)
        return self.client.rating(code)

    def get_chip(self, code: str) -> dict:
        """获取筹码分布"""
        code = normalize_stock_code(code)
        return self.client.chip(code)
