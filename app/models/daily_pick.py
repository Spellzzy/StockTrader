"""每日全 A 摘选 Top N 记录与次日表现复盘

一条记录 = 一个交易日 + 一个时段（am 午盘 11:30 / pm 收盘 15:30）的摘选快照；
次日行情就绪后把表现回填到同一行，便于按日期/时段回看「当时选了什么 → 后来涨了多少」。

am 版基准锁定摘选时点的实时快照价，给「当日收盘 / 次日开盘 / 次日收盘」三段表现；
pm 版沿用摘选日收盘价 → 次日开盘 / 次日收盘。
"""

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DailyPick(Base):
    """每日摘选记录（含次日复盘结果）"""

    __tablename__ = "daily_picks"
    __table_args__ = (
        UniqueConstraint("pick_date", "slot", name="uq_daily_picks_date_slot"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pick_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    slot: Mapped[str] = mapped_column(
        String(8), nullable=False, default="pm", server_default="pm"
    )
    review_date: Mapped[str] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")

    run_id: Mapped[int] = mapped_column(Integer, nullable=True)
    params_hash: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    pool: Mapped[str] = mapped_column(String(64), nullable=False, default="all_a")
    universe_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    star_excluded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gem_excluded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_n: Mapped[int] = mapped_column(Integer, nullable=False, default=5)

    picks_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    review_json: Mapped[str] = mapped_column(Text, nullable=True)
    avg_same_close_pct: Mapped[float] = mapped_column(Float, nullable=True)
    avg_open_pct: Mapped[float] = mapped_column(Float, nullable=True)
    avg_close_pct: Mapped[float] = mapped_column(Float, nullable=True)
    win_rate: Mapped[float] = mapped_column(Float, nullable=True)
    up_count: Mapped[int] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
