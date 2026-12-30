"""运维后台任务管理器（Web 端一键补跑每日摘选 / 增量补训模型）

与 scan_tasks / train_tasks 保持一致：单机单用户 daemon 线程 + 最近 20 条状态缓存。
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class OpsTask:
    def __init__(self, kind: str, title: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.title = title
        self.status = "running"  # running / done / failed
        self.progress = 0
        self.message = "正在启动…"
        self.error = ""
        self.result: Optional[dict] = None
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.finished_at: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
            "error": self.error,
            "result": self.result,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class OpsTaskManager:
    MAX_KEEP = 20

    def __init__(self):
        self._tasks: dict[str, OpsTask] = {}
        self._lock = threading.Lock()
        self._current: Optional[str] = None

    def start(self, kind: str, title: str, runner: Callable[[OpsTask], dict]) -> dict:
        with self._lock:
            if self._current:
                cur = self._tasks.get(self._current)
                if cur and cur.status == "running":
                    return {"task_id": cur.id, "already_running": True, "title": cur.title}

            task = OpsTask(kind=kind, title=title)
            self._tasks[task.id] = task
            self._current = task.id
            if len(self._tasks) > self.MAX_KEEP:
                oldest = sorted(self._tasks.values(), key=lambda t: t.started_at)[0]
                self._tasks.pop(oldest.id, None)

            t = threading.Thread(
                target=self._run, args=(task, runner), daemon=True, name=f"ops-{kind}-{task.id}"
            )
            t.start()
        return {"task_id": task.id, "already_running": False, "title": task.title}

    def _run(self, task: OpsTask, runner: Callable[[OpsTask], dict]) -> None:
        try:
            res = runner(task)
            task.result = res
            task.status = "done"
            task.progress = 100
            if not task.message or task.message == "正在启动…":
                task.message = "执行完成"
        except Exception as e:
            logger.exception(f"运维后台任务失败 [{task.kind}] {task.id}: {e}")
            task.status = "failed"
            task.error = str(e)
            task.message = f"执行失败：{e}"
        finally:
            task.finished_at = datetime.now().isoformat(timespec="seconds")

    def get(self, task_id: str) -> Optional[dict]:
        with self._lock:
            t = self._tasks.get(task_id)
            return t.to_dict() if t else None

    def current(self) -> Optional[dict]:
        with self._lock:
            if not self._current:
                return None
            t = self._tasks.get(self._current)
            return t.to_dict() if t else None


OPS_TASKS = OpsTaskManager()
