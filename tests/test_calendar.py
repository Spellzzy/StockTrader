"""交易日历"""

from datetime import date

from app.domain.calendar import TradingCalendar


def test_weekend_is_not_trading_day():
    cal = TradingCalendar()
    assert cal.is_trading_day(date(2026, 10, 31)) is False  # 周六
    assert cal.is_trading_day(date(2026, 11, 1)) is False   # 周日


def test_weekday_is_trading_day():
    assert TradingCalendar().is_trading_day(date(2026, 10, 30)) is True  # 周五


def test_holiday_overrides_weekday():
    cal = TradingCalendar(holidays=["2026-10-30"])
    assert cal.is_trading_day(date(2026, 10, 30)) is False


def test_workday_overrides_weekend():
    """调休上班的周末按交易日处理"""
    cal = TradingCalendar(workdays=["2026-10-31"])
    assert cal.is_trading_day(date(2026, 10, 31)) is True


def test_next_trading_day_skips_weekend():
    # 2026-10-30 是周五
    assert TradingCalendar().next_trading_day(date(2026, 10, 30)) == date(2026, 10, 30)
    assert TradingCalendar().next_trading_day(date(2026, 10, 31)) == date(2026, 11, 2)


def test_previous_trading_day():
    assert TradingCalendar().previous_trading_day(date(2026, 11, 1)) == date(2026, 10, 30)


def test_next_trading_day_skips_holiday_run():
    cal = TradingCalendar(holidays=["2026-10-30", "2026-11-02"])
    assert cal.next_trading_day(date(2026, 10, 30)) == date(2026, 11, 3)


def test_from_config_reads_market_section():
    cal = TradingCalendar.from_config({"market": {"holidays": ["2026-01-01"]}})
    assert cal.is_trading_day(date(2026, 1, 1)) is False


def test_2026_exchange_holidays_in_config_template():
    """模板里的 2026 休市表必须挡住工作日休市、放行节后首日"""
    from pathlib import Path

    import yaml

    template = Path(__file__).resolve().parent.parent / "config.yaml.example"
    cfg = yaml.safe_load(template.read_text(encoding="utf-8"))
    cal = TradingCalendar.from_config(cfg)

    for day in ("2026-01-01", "2026-02-23", "2026-05-01", "2026-10-07"):
        assert cal.is_trading_day(day) is False
    for day in ("2026-01-05", "2026-02-24", "2026-05-06", "2026-10-08"):
        assert cal.is_trading_day(day) is True


def test_2027_exchange_holidays_in_config_template():
    """模板里的 2027 休市表必须挡住法定休市日、放行节后首日"""
    from pathlib import Path

    import yaml

    template = Path(__file__).resolve().parent.parent / "config.yaml.example"
    cfg = yaml.safe_load(template.read_text(encoding="utf-8"))
    cal = TradingCalendar.from_config(cfg)

    for day in (
        "2027-01-01",  # 元旦
        "2027-02-05", "2027-02-12",  # 春节
        "2027-04-05",  # 清明
        "2027-05-03", "2027-05-05",  # 劳动节
        "2027-06-09",  # 端午
        "2027-09-15",  # 中秋
        "2027-10-01", "2027-10-07",  # 国庆
    ):
        assert cal.is_trading_day(day) is False, f"{day} 应为 2027 休市日"

    for day in (
        "2027-01-04", "2027-02-15", "2027-04-06",
        "2027-05-06", "2027-06-10", "2027-09-16", "2027-10-08",
    ):
        assert cal.is_trading_day(day) is True, f"{day} 应为 2027 节后开市日"
