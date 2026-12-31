"""运维健康巡检服务：定时任务状态 + 日志摘要 + 存储巡检 + 环境自检

供 Web「设置 / 运维」页与脚本查询使用，所有查询均只读、容错、不抛异常阻断页面。
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.config import PROJECT_ROOT
from app.services.doctor_service import run_checks
from app.services.maintenance_service import MaintenanceService

logger = logging.getLogger(__name__)

DEFAULT_TASK_NAMES = (
    "StockAI_StrategyAlert",
    "StockAI_AM",
    "StockAI_DailyPick_AM",
    "StockAI_PM",
    "StockAI_DailyPick_PM",
    "StockAI_ModelSync",
)

TASK_LABELS = {
    "StockAI_StrategyAlert": "09:00 策略操作提醒",
    "StockAI_AM": "10:00 早盘智能日报",
    "StockAI_DailyPick_AM": "11:30 午盘全 A Top5",
    "StockAI_PM": "14:30 尾盘智能日报",
    "StockAI_DailyPick_PM": "15:30 收盘全 A Top5",
    "StockAI_ModelSync": "周日 20:00 模型周度补训",
}

LOG_GROUPS = (
    ("strategy_alert", "9:00 策略提醒", "strategy_alert_*.log"),
    ("digest", "智能日报", "digest_*.log"),
    ("daily_pick", "每日全 A Top5", "daily_pick_*.log"),
    ("model_sync", "模型周度补训", "model_sync_*.log"),
    ("main", "主程序日志", "stock-ai.log"),
)


def classify_task_result(code: Optional[int]) -> tuple[str, str]:
    """把 Windows Task Scheduler 的 LastTaskResult 转成可读状态"""
    if code is None:
        return "unknown", "未知"
    if code == 0:
        return "ok", "正常 (0)"
    if code == 267009:  # 0x41301 SCHED_S_TASK_RUNNING
        return "running", "运行中"
    if code == 267011:  # 0x41303 SCHED_S_TASK_HAS_NOT_RUN
        return "pending", "尚未运行"
    if code in (3221225786, -1073741510):  # 0xC000013A STATUS_CONTROL_C_EXIT
        return "error", "被中断/窗口关闭 (0xC000013A)"
    return "error", f"异常退出 ({code})"


TASK_STATES = {
    0: "Unknown",
    1: "Disabled",
    2: "Queued",
    3: "Ready",
    4: "Running",
}


def _ps_query_tasks(task_names: tuple[str, ...]) -> list[dict]:
    names_literal = ",".join(f"'{n}'" for n in task_names)
    ps = (
        "$svc = New-Object -ComObject Schedule.Service; "
        "$svc.Connect(); "
        "$root = $svc.GetFolder('\\'); "
        f"$names = @({names_literal}); "
        "$out = foreach ($n in $names) { "
        "  try { "
        "    $t = $root.GetTask($n); "
        "    $s = $t.Definition.Settings; "
        "    [PSCustomObject]@{ "
        "      name=$n; exists=$true; state=[int]$t.State; "
        "      hidden=[bool]$s.Hidden; "
        "      stop_on_battery=[bool]$s.StopIfGoingOnBatteries; "
        "      last_run=if($t.LastRunTime.Year -gt 1999){$t.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss')}else{''}; "
        "      next_run=if($t.NextRunTime.Year -gt 1999){$t.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss')}else{''}; "
        "      last_result=[int64]$t.LastTaskResult "
        "    } "
        "  } catch { "
        "    [PSCustomObject]@{ name=$n; exists=$false } "
        "  } "
        "}; "
        "$out | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=8,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    raw = json.loads(proc.stdout.strip())
    return raw if isinstance(raw, list) else [raw]


def collect_scheduled_tasks(task_names: tuple[str, ...] = DEFAULT_TASK_NAMES) -> dict:
    """采集 Windows 计划任务运行状态（非 Windows 平台优雅降级）"""
    if sys.platform != "win32":
        return {"platform": sys.platform, "supported": False, "tasks": [], "note": "仅 Windows 展示计划任务状态"}

    try:
        rows = _ps_query_tasks(task_names)
    except Exception as e:
        logger.warning(f"查询 Windows 计划任务失败: {e}")
        return {"platform": sys.platform, "supported": True, "tasks": [], "error": str(e)}

    tasks = []
    for item in rows:
        name = str(item.get("name") or "")
        exists = bool(item.get("exists"))
        if not exists:
            tasks.append({
                "name": name,
                "label": TASK_LABELS.get(name, name),
                "exists": False,
                "status": "missing",
                "result_text": "未注册",
                "state": "-",
                "hidden": False,
                "last_run": "",
                "next_run": "",
                "last_result": None,
            })
            continue
        code = item.get("last_result")
        status, result_text = classify_task_result(code)
        raw_state = item.get("state")
        state_text = TASK_STATES.get(raw_state, str(raw_state or "")) if isinstance(raw_state, int) else str(raw_state or "")
        tasks.append({
            "name": name,
            "label": TASK_LABELS.get(name, name),
            "exists": True,
            "status": status,
            "result_text": result_text,
            "state": state_text,
            "hidden": bool(item.get("hidden")),
            "stop_on_battery": bool(item.get("stop_on_battery")),
            "last_run": item.get("last_run") or "",
            "next_run": item.get("next_run") or "",
            "last_result": code,
        })
    return {"platform": sys.platform, "supported": True, "tasks": tasks}


def collect_recent_logs(log_dir: Optional[Path] = None) -> list[dict]:
    """扫描各定时任务最新一份日志的错误/警告统计与末条消息"""
    root = Path(log_dir) if log_dir is not None else (PROJECT_ROOT / "logs")
    items = []
    for key, label, pattern in LOG_GROUPS:
        latest: Optional[Path] = None
        if root.exists():
            matches = sorted(
                (p for p in root.glob(pattern) if p.is_file()),
                key=lambda p: (p.name, p.stat().st_mtime),
            )
            if matches:
                latest = matches[-1]
        if latest is None:
            items.append({
                "key": key,
                "label": label,
                "file": "",
                "updated_at": "",
                "size": 0,
                "errors": 0,
                "warnings": 0,
                "last_line": "",
                "last_error": "",
            })
            continue

        try:
            lines = latest.read_text(encoding="utf-8", errors="replace").splitlines()
            st = latest.stat()
        except OSError:
            lines, st = [], None

        errors = [ln for ln in lines if " ERROR " in ln or "❌" in ln or "Traceback" in ln]
        warnings = [ln for ln in lines if " WARNING " in ln]
        non_empty = [ln.strip() for ln in lines if ln.strip()]
        items.append({
            "key": key,
            "label": label,
            "file": latest.name,
            "updated_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds") if st else "",
            "size": st.st_size if st else 0,
            "errors": len(errors),
            "warnings": len(warnings),
            "last_line": non_empty[-1][:180] if non_empty else "",
            "last_error": errors[-1][:180] if errors else "",
        })
    return items


def read_log_tail(name: str, lines: int = 120, log_dir: Optional[Path] = None) -> dict:
    """安全读取 logs/ 目录下单个日志文件的末尾 N 行（防路径穿越）"""
    if not name or Path(name).name != name or name.startswith(".") or Path(name).suffix != ".log":
        raise ValueError("非法日志文件名")
    root = Path(log_dir) if log_dir is not None else (PROJECT_ROOT / "logs")
    path = root / name
    if not path.is_file():
        raise FileNotFoundError(f"日志文件不存在: {name}")
    limit = max(10, min(1000, int(lines or 120)))
    all_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    tail = all_lines[-limit:]
    st = path.stat()
    return {
        "name": path.name,
        "total_lines": len(all_lines),
        "shown_lines": len(tail),
        "size": st.st_size,
        "updated_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
        "content": "\n".join(tail),
    }


def collect_ops_health(
    *,
    include_tasks: bool = True,
    log_dir: Optional[Path] = None,
    maintenance: Optional[MaintenanceService] = None,
) -> dict:
    """汇总定时任务、近期日志、存储巡检与环境自检"""
    tasks = collect_scheduled_tasks() if include_tasks else {"platform": sys.platform, "supported": False, "tasks": []}
    logs = collect_recent_logs(log_dir=log_dir)
    gc_svc = maintenance or MaintenanceService(log_dir=log_dir)
    storage = gc_svc.run(apply=False)
    doctor = run_checks()
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "tasks": tasks,
        "logs": logs,
        "storage": {
            "total_files": storage["total_files"],
            "total_bytes": storage["total_bytes"],
            "web_writes_rows": storage["web_writes_rows"],
            "categories": {
                k: {kk: vv for kk, vv in v.items() if kk != "items"}
                for k, v in storage["categories"].items()
            },
            "expired_active_models": storage["expired_active_models"],
            "missing_watched_models": storage["missing_watched_models"],
        },
        "doctor": {
            "ready": doctor["ready"],
            "checks": doctor["checks"],
        },
    }
