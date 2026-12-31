#!/usr/bin/env python
"""每日 9:00 策略操作提醒（微信推送）

内容（5/5 全命中 + T+1 开盘买 / T+2 开盘卖）：
    - 今日买入：上一交易日收盘版摘选里 5/5 全命中，给出昨收与买入限价（昨收 ×1.03）
    - 今日卖出：昨日开盘已买入的持仓，提示今日 9:25 开盘价卖出（附昨收与挂单参考价）

使用方式:
    python scripts/scheduled_strategy_alert.py            # 生成并推送
    python scripts/scheduled_strategy_alert.py --dry-run  # 只打印正文，不推送
    python scripts/scheduled_strategy_alert.py --no-push  # 打印但不推送
    python scripts/scheduled_strategy_alert.py --force    # 非交易日也执行

Windows 计划任务（每天 9:00，必须用绝对路径；计划任务默认工作目录是 System32）:
    schtasks /create /tn "StockAI_StrategyAlert" /tr "\"C:\\...\\python.exe\" \"C:\\...\\scripts\\scheduled_strategy_alert.py\"" /sc daily /st 09:00 /f

保证前一交易日 15:30 的 StockAI_DailyPick_PM 已成功写入 data/reports / daily_picks 表；
否则 9:00 会提示“未找到上一交易日收盘摘选记录，今日无买入信号”。
"""

import argparse
import logging
import os
import sys
from datetime import datetime

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
os.chdir(project_root)

if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def setup_logging():
    from app.logging_setup import setup_logging as _setup

    _setup(
        level="INFO",
        log_dir=os.path.join(project_root, "logs"),
        log_file=f"strategy_alert_{datetime.now().strftime('%Y%m%d')}.log",
    )
    return logging.getLogger("scheduled_strategy_alert")


def main():
    parser = argparse.ArgumentParser(description="每日 9:00 策略操作提醒（微信推送）")
    parser.add_argument("--dry-run", action="store_true", help="只打印正文，不推送")
    parser.add_argument("--no-push", action="store_true", help="不推送（仍打印）")
    parser.add_argument("--force", action="store_true", help="非交易日也执行")
    parser.add_argument("--capital", type=float, default=None,
                        help="参考资金（默认取配置 pick_strategy.initial_cash / 100000）")
    parser.add_argument("--basic", action="store_true",
                        help="基础模式：跳过大盘 MA20 风控灯、候选排雷与目标高点附带信息")
    args = parser.parse_args()

    logger = setup_logging()
    try:
        from app.db.database import init_db
        from app.services.strategy_alert_service import (
            StrategyAlertService,
            build_alert_message,
            build_alert_title,
        )

        init_db()
        config = {}
        if args.capital is not None:
            config["initial_cash"] = args.capital
        svc = StrategyAlertService(config=config)

        if not args.force and not svc.calendar.is_trading_day():
            logger.info("今天不是交易日，跳过。使用 --force 强制执行")
            return

        alert = svc.build(enrich=not args.basic)
        message = build_alert_message(alert)
        print(message)

        if args.dry_run or args.no_push:
            logger.info("未推送（dry-run/no-push）")
            return

        from app.services.notification import NotificationLevel, NotificationManager

        notifier = NotificationManager()
        if not notifier.is_enabled:
            logger.warning("推送未启用或没有可用渠道，请检查 config.yaml / .env 的 notification 配置")
            return

        title = build_alert_title(alert)
        results = notifier.notify(
            title=title,
            content=message,
            level=NotificationLevel.INFO,
            raw_content=True,
        )
        for ch_name, success, err in results or []:
            if success:
                logger.info(f"✅ {ch_name} 推送成功")
            else:
                logger.error(f"❌ {ch_name} 推送失败: {err}")
    except Exception as e:
        logger.exception(f"策略操作提醒执行异常: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
