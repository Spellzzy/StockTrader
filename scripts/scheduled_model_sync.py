#!/usr/bin/env python
"""每周 AI 模型自动增量补训 + 垃圾清理脚本

建议注册到 Windows 计划任务（每周六 10:00 无黑框运行）:
    schtasks /create /tn "StockAI_ModelSync" /tr "wscript.exe //nologo \"C:\\...\\scripts\\run_hidden.vbs\" \"C:\\...\\scripts\\scheduled_model_sync.py\"" /sc weekly /d SAT /st 10:00 /f

用法:
    python scripts/scheduled_model_sync.py                 # 补齐缺失 + 重训超期 + 自动 gc
    python scripts/scheduled_model_sync.py --dry-run       # 只预览待训练清单
    python scripts/scheduled_model_sync.py --max-count 10  # 每次最多训 10 只
    python scripts/scheduled_model_sync.py --no-push       # 不推送摘要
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
        log_file=f"model_sync_{datetime.now().strftime('%Y%m%d')}.log",
    )
    return logging.getLogger("scheduled_model_sync")


def main():
    parser = argparse.ArgumentParser(description="AI 模型周度自动增量补训与清理")
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不训练不清理")
    parser.add_argument("--missing-only", action="store_true", help="只补缺失模型，不重训超期模型")
    parser.add_argument("--max-count", type=int, default=0, help="单次最多训练只数（0=不限）")
    parser.add_argument("--no-gc", action="store_true", help="训练后不自动运行 gc")
    parser.add_argument("--no-push", action="store_true", help="不推送结果摘要")
    args = parser.parse_args()

    logger = setup_logging()
    try:
        from app.db.database import init_db
        from app.services.model_sync_service import ModelSyncService

        init_db()
        svc = ModelSyncService()
        res = svc.sync(
            apply=not args.dry_run,
            include_expired=not args.missing_only,
            max_count=args.max_count,
            run_gc=not args.no_gc,
        )

        lines = [
            f"## 🧠 模型周度巡检与补训 · {res['generated_at']}",
            "",
            f"- 活跃标的：{res['active_count']} 只（缺失 {len(res['missing'])} / 超期 {len(res['expired'])} / 有效 {len(res['up_to_date'])}）",
            f"- 本次队列：{len(res['queue'])} 只（模式：{'预览' if res['dry_run'] else '已执行'}）",
        ]
        if not res["dry_run"]:
            lines.append(f"- 训练结果：成功 {len(res['trained'])} 只 · 失败 {len(res['failed'])} 只")
            if res.get("gc"):
                gc = res["gc"]
                lines.append(
                    f"- 自动清理：删除 {gc['deleted_files']} 个旧文件"
                    f"（{gc['deleted_bytes'] / (1024 * 1024):.2f} MB）与 {gc['web_writes_rows']} 条旧审计"
                )
        msg = "\n".join(lines)
        print(msg)
        logger.info(msg.replace("\n", " | "))

        if args.dry_run or args.no_push or (not res["trained"] and not res["failed"]):
            return

        from app.services.notification import NotificationLevel, NotificationManager

        notifier = NotificationManager()
        if notifier.is_enabled:
            notifier.notify(
                title=f"🧠 模型巡检完成 · 成功{len(res['trained'])}/失败{len(res['failed'])}",
                content=msg,
                level=NotificationLevel.INFO,
                raw_content=True,
            )
    except Exception as e:
        logger.exception(f"模型自动补训任务异常: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
