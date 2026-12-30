"""候选股排雷引擎（规则基线 + 可选 LLM 复核）

用于在每日 9:00 买入决策前或选股命中后，快速扫描候选标的的潜在风险：
    1. 名称与交易状态：ST / *ST / 退市 / 停牌警示
    2. 公告与新闻关键词：立案调查、监管警示、违约冻结、商誉减值、大额减持、问询函、预亏等
    3. 筹码与过热交易特征：高换手（≥20%）、20日暴涨（≥40%）、近涨停过热、负市盈率亏损
    4. 可选 LLM 深度复核：配置了 API Key / Ollama 时附带语义风险提示；未配置时零报错降级为纯规则引擎
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from app.models.stock import normalize_stock_code
from app.services.market_service import MarketService

logger = logging.getLogger(__name__)

HIGH_RISK_NEWS_KEYWORDS = (
    "立案",
    "证监会调查",
    "行政处罚",
    "警示函",
    "监管函",
    "退市风险",
    "退市整理",
    "被实施",
    "财务造假",
    "违约",
    "冻结",
    "查封",
    "破产",
    "重整",
    "重大诉讼",
    "大额计提",
    "商誉减值",
    "业绩变脸",
    "资金占用",
    "违规担保",
)

MEDIUM_RISK_NEWS_KEYWORDS = (
    "减持",
    "问询函",
    "关注函",
    "预亏",
    "首亏",
    "续亏",
    "亏损",
    "大幅下滑",
    "质押",
    "解禁",
    "异动",
    "风险提示",
    "澄清公告",
)

ST_DELIST_KEYWORDS = ("*ST", "ST", "退市", "退", "PT", "暂停")


def _safe_float(v, default: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _extract_news_titles(raw) -> list[dict]:
    """兼容 MarketService.get_news 返回的 dict / list 结构"""
    if not raw:
        return []
    rows = raw
    if isinstance(raw, dict):
        for k in ("items", "news", "list", "data", "articles"):
            if isinstance(raw.get(k), list):
                rows = raw[k]
                break
        else:
            rows = []
    if not isinstance(rows, list):
        return []
    out = []
    for item in rows[:15]:
        if isinstance(item, dict):
            title = str(item.get("title") or item.get("Title") or item.get("summary") or "").strip()
            pub = str(item.get("time") or item.get("publish_time") or item.get("date") or "").strip()
            if title:
                out.append({"title": title, "time": pub})
        elif isinstance(item, str) and item.strip():
            out.append({"title": item.strip(), "time": ""})
    return out


class RiskScreenService:
    """候选股排雷服务（纯只读）"""

    def __init__(self, market=None, llm=None):
        self._market = market
        self._llm = llm

    @property
    def market(self):
        if self._market is None:
            self._market = MarketService()
        return self._market

    @property
    def llm(self):
        if self._llm is None:
            from app.ai.llm_analyzer import LLMAnalyzer

            self._llm = LLMAnalyzer()
        return self._llm

    def screen_one(
        self,
        code: str,
        *,
        name: str = "",
        quote: Optional[dict] = None,
        use_llm: bool = False,
    ) -> dict:
        norm = normalize_stock_code(code)
        q = quote
        if q is None:
            try:
                q = (self.market.get_quote(norm) or {}).get(norm) or {}
            except Exception as e:
                logger.warning(f"排雷获取行情失败 {norm}: {e}")
                q = {}
        q = q if isinstance(q, dict) else {}

        stock_name = str(q.get("name") or name or "").strip()
        price = _safe_float(q.get("price"))
        change_pct = _safe_float(q.get("change_percent"))
        turnover = _safe_float(q.get("turnover"))
        pe = _safe_float(q.get("pe"))

        flags: list[dict] = []
        score = 0

        # 1. ST / 退市警示
        upper_name = stock_name.upper()
        if any(k in upper_name for k in ST_DELIST_KEYWORDS):
            flags.append({
                "level": "high",
                "category": "状态风险",
                "message": f"股票名称含风险警示标识（{stock_name}）",
            })
            score += 60

        # 2. 新闻与公告关键词扫描
        news_items: list[dict] = []
        try:
            raw_news = self.market.get_news(norm, count=12)
            news_items = _extract_news_titles(raw_news)
        except Exception as e:
            logger.debug(f"排雷获取新闻失败 {norm}: {e}")

        high_hits: list[dict] = []
        med_hits: list[dict] = []
        seen_kw: set[str] = set()
        for item in news_items:
            title = item["title"]
            matched_high = [k for k in HIGH_RISK_NEWS_KEYWORDS if k in title]
            if matched_high:
                high_hits.append({"keyword": matched_high[0], "title": title, "time": item["time"]})
                seen_kw.add(matched_high[0])
                continue
            matched_med = [k for k in MEDIUM_RISK_NEWS_KEYWORDS if k in title]
            if matched_med:
                med_hits.append({"keyword": matched_med[0], "title": title, "time": item["time"]})
                seen_kw.add(matched_med[0])

        if high_hits:
            kws = "、".join(dict.fromkeys(h["keyword"] for h in high_hits))
            flags.append({
                "level": "high",
                "category": "舆情高危",
                "message": f"近期新闻命中高危关键词（{kws}），共 {len(high_hits)} 条",
            })
            score += min(50, 30 + (len(high_hits) - 1) * 10)

        if med_hits:
            kws = "、".join(dict.fromkeys(h["keyword"] for h in med_hits))
            flags.append({
                "level": "medium",
                "category": "舆情提醒",
                "message": f"近期新闻提及关注词（{kws}），共 {len(med_hits)} 条",
            })
            score += min(25, 12 + (len(med_hits) - 1) * 5)

        # 3. 交易过热 / 短期暴涨 / 亏损估值
        if turnover >= 20.0:
            flags.append({
                "level": "medium",
                "category": "筹码过热",
                "message": f"当日换手率高达 {turnover:.1f}%（≥20%），短线分歧较大",
            })
            score += 15

        if abs(change_pct) >= 9.5:
            flags.append({
                "level": "medium",
                "category": "波动过热",
                "message": f"当日涨跌幅 {change_pct:+.2f}%，谨防追高回撤或跌停流动性风险",
            })
            score += 12

        if pe < 0:
            flags.append({
                "level": "medium",
                "category": "基本面",
                "message": f"动态市盈率为负（PE={pe:.1f}），提示阶段性亏损",
            })
            score += 10

        ret_20d = None
        try:
            df = self.market.get_kline_df(norm, period="day", count=25, adjust="qfq")
            if df is not None and len(df) >= 21 and "close" in df.columns:
                c0 = _safe_float(df["close"].iloc[-21])
                c1 = _safe_float(df["close"].iloc[-1])
                if c0 > 0 and c1 > 0:
                    ret_20d = round((c1 / c0 - 1) * 100, 2)
                    if ret_20d >= 40.0:
                        flags.append({
                            "level": "medium",
                            "category": "短期涨幅",
                            "message": f"近 20 日累计涨幅 {ret_20d:+.1f}%（≥40%），高位获利盘偏重",
                        })
                        score += 15
        except Exception as e:
            logger.debug(f"排雷获取20日K线失败 {norm}: {e}")

        score = min(100, score)
        has_high = any(f["level"] == "high" for f in flags)
        if has_high or score >= 45:
            level = "high"
            verdict = "高风险 · 建议规避"
        elif score >= 15:
            level = "medium"
            verdict = "中风险 · 需核对公告"
        else:
            level = "low"
            verdict = "低风险 · 规则放行"

        llm_review = None
        llm_used = False
        llm_note = ""
        if use_llm:
            if self.llm.is_configured:
                try:
                    rep = self.llm.analyze(norm)
                    if rep and not rep.error:
                        llm_used = True
                        llm_review = {
                            "overall_rating": rep.overall_rating,
                            "confidence": rep.confidence,
                            "news_sentiment": rep.news_sentiment,
                            "risk_warnings": rep.risk_warnings or [],
                            "news_summary": rep.news_summary,
                        }
                    else:
                        llm_note = f"LLM 复核未返回有效结果：{getattr(rep, 'error', '未知错误')}"
                except Exception as e:
                    llm_note = f"LLM 复核调用失败：{e}"
            else:
                llm_note = "未配置 LLM API Key，仅展示本地规则排雷结果"

        return {
            "code": norm,
            "name": stock_name,
            "price": round(price, 2) if price > 0 else None,
            "change_percent": round(change_pct, 2),
            "turnover": round(turnover, 2) if turnover > 0 else None,
            "pe": round(pe, 2) if pe != 0 else None,
            "ret_20d": ret_20d,
            "risk_level": level,
            "risk_score": score,
            "verdict": verdict,
            "flags": flags,
            "news_checked": len(news_items),
            "news_hits": (high_hits + med_hits)[:8],
            "llm_used": llm_used,
            "llm_note": llm_note,
            "llm_review": llm_review,
        }

    def screen_many(
        self,
        codes: list[str],
        *,
        names: Optional[dict[str, str]] = None,
        use_llm: bool = False,
    ) -> dict:
        clean_codes: list[str] = []
        seen: set[str] = set()
        for raw in codes:
            c = str(raw or "").strip()
            if not c:
                continue
            norm = normalize_stock_code(c)
            if norm not in seen:
                seen.add(norm)
                clean_codes.append(norm)

        quotes: dict[str, dict] = {}
        if clean_codes:
            try:
                raw_q = self.market.get_quote(*clean_codes)
                if isinstance(raw_q, dict):
                    quotes = raw_q
            except Exception as e:
                logger.warning(f"排雷批量拉取行情失败: {e}")

        items = []
        for c in clean_codes:
            nm = (names or {}).get(c, "")
            items.append(self.screen_one(c, name=nm, quote=quotes.get(c), use_llm=use_llm))

        # 按风险分从高到低排序，高风险排最前
        items.sort(key=lambda x: (-x["risk_score"], x["code"]))
        return {
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "total": len(items),
            "high_count": sum(1 for x in items if x["risk_level"] == "high"),
            "medium_count": sum(1 for x in items if x["risk_level"] == "medium"),
            "low_count": sum(1 for x in items if x["risk_level"] == "low"),
            "use_llm": use_llm,
            "items": items,
        }
