"""
Unified Long-Task Orchestrator for Glamor PC Control.

Coordinates full-auto multi-step Desktop Computer Use (vision_agent) and
LING SolidWorks COM automation (sw_agent / sw_pycom), enforces screen-check
verification, and broadcasts live progress snapshots to both the Windows
desktop overlay and the ESP32-S3 LCD over USB/Wi-Fi.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional


class PcTaskManager:
    """Thread-safe coordinator and state broadcaster for long-running PC tasks."""

    def __init__(self, log_cb: Optional[Callable[[str, str], None]] = None) -> None:
        self._lock = threading.Lock()
        self._log_cb = log_cb
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self._task_seq = 0
        self._last_emit_ts = 0.0
        self._last_emit_sig = ""
        self._state: Dict[str, Any] = {
            "task_id": 0,
            "state": "idle",  # idle | started | running | verifying | done | error | cancelled
            "running": False,
            "kind": "",
            "goal": "",
            "step": 0,
            "total": 0,
            "percent": 0,
            "title": "",
            "detail": "",
            "summary": "",
            "silent": False,
            "started_at": 0.0,
            "elapsed_sec": 0.0,
            "history": [],
        }

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def unsubscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            snap["history"] = list(self._state.get("history") or [])
            if snap["running"] and snap["started_at"] > 0:
                snap["elapsed_sec"] = round(max(0.0, time.monotonic() - float(snap["started_at"])), 1)
            return snap

    @staticmethod
    def to_wire_payload(snap: Dict[str, Any]) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": "pc_task_status",
            "task_id": int(snap.get("task_id") or 0),
            "state": str(snap.get("state") or "idle"),
            "step": int(snap.get("step") or 0),
            "total": int(snap.get("total") or 0),
            "percent": int(snap.get("percent") or 0),
            "title": str(snap.get("title") or "")[:60],
            "detail": str(snap.get("detail") or "")[:120],
            "summary": str(snap.get("summary") or "")[:230],
        }
        if snap.get("silent"):
            payload["silent"] = True
        return payload

    def get_status_text(self) -> str:
        st = self.get_snapshot()
        if st["running"]:
            total_part = f"/{st['total']}" if st["total"] > 0 else ""
            return (
                f"正在后台全自动执行「{st['goal'][:40]}」（第{st['step']}{total_part}步"
                f" · {st['percent']}%: {st['detail'] or st['title']}，已耗时 {st['elapsed_sec']}s）。"
            )
        if st["state"] == "done" and st["summary"]:
            return f"最近任务「{st['goal'][:36]}」已完成：{st['summary']}"
        if st["state"] == "cancelled":
            return f"最近任务「{st['goal'][:36]}」已中止：{st['summary'] or '用户取消'}"
        if st["state"] == "error":
            return f"最近任务「{st['goal'][:36]}」执行异常：{st['summary'] or st['detail']}"
        return "当前没有正在运行的电脑长任务。"

    def _emit_snapshot(self, snap: Dict[str, Any], force: bool = False) -> None:
        now = time.monotonic()
        sig = f"{snap['task_id']}|{snap['state']}|{snap['step']}|{snap['total']}|{snap['percent']}|{snap['detail']}|{snap['summary']}"
        if not force and sig == self._last_emit_sig:
            return
        if not force and snap["state"] == "running" and (now - self._last_emit_ts) < 0.12 and sig.split("|")[:4] == self._last_emit_sig.split("|")[:4]:
            return
        self._last_emit_ts = now
        self._last_emit_sig = sig
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(dict(snap))
            except Exception:
                pass

    def update_progress(
        self,
        task_id: int,
        *,
        state: Optional[str] = None,
        step: Optional[int] = None,
        total: Optional[int] = None,
        percent: Optional[int] = None,
        title: Optional[str] = None,
        detail: Optional[str] = None,
        summary: Optional[str] = None,
        history_item: Optional[str] = None,
        force: bool = False,
    ) -> None:
        snap: Optional[Dict[str, Any]] = None
        with self._lock:
            if int(self._state.get("task_id") or 0) != int(task_id):
                return
            if state is not None:
                self._state["state"] = state
                self._state["running"] = state in ("started", "running", "verifying")
            if step is not None:
                self._state["step"] = max(0, int(step))
            if total is not None:
                self._state["total"] = max(0, int(total))
            if title is not None:
                self._state["title"] = str(title).strip()
            if detail is not None:
                self._state["detail"] = str(detail).strip()
            if summary is not None:
                self._state["summary"] = str(summary).strip()
            if percent is not None:
                self._state["percent"] = max(0, min(100, int(percent)))
            elif self._state["state"] == "done":
                self._state["percent"] = 100
            elif self._state["state"] == "verifying":
                self._state["percent"] = max(int(self._state.get("percent") or 0), 90)
            elif self._state["total"] > 0 and self._state["step"] > 0:
                calc = int(round((self._state["step"] / float(self._state["total"])) * 88.0))
                self._state["percent"] = max(5, min(92, calc))
            if history_item:
                hist = list(self._state.get("history") or [])
                hist.append(str(history_item).strip())
                self._state["history"] = hist[-12:]
            if self._state["started_at"] > 0:
                self._state["elapsed_sec"] = round(max(0.0, time.monotonic() - float(self._state["started_at"])), 1)
            snap = dict(self._state)
            snap["history"] = list(self._state.get("history") or [])

        if snap is not None:
            is_phase = state in ("started", "verifying", "done", "error", "cancelled")
            self._emit_snapshot(snap, force=force or is_phase)

    def launch_and_wait(
        self,
        *,
        kind: str,
        goal: str,
        title: str,
        total_hint: int,
        runner: Callable[[Callable[..., None]], str],
        sync_wait_sec: float = 12.0,
        executor: Any = None,
        silent: bool = False,
    ) -> str:
        with self._lock:
            if self._state.get("running"):
                return (
                    f"上一项任务「{self._state.get('goal', '')[:32]}」正在第"
                    f"{self._state.get('step', 0)}/{self._state.get('total', 0)}步执行"
                    f"（{self._state.get('detail', '')}），请稍候或说“停止AI任务”。"
                )
            self._task_seq += 1
            tid = self._task_seq
            self._state = {
                "task_id": tid,
                "state": "started",
                "running": True,
                "kind": kind,
                "goal": goal,
                "step": 0,
                "total": max(1, int(total_hint)),
                "percent": 5,
                "title": title[:64],
                "detail": "任务已启动，正在初始化执行...",
                "summary": "",
                "silent": bool(silent),
                "started_at": time.monotonic(),
                "elapsed_sec": 0.0,
                "history": [f"[开始] {title[:48]}"],
            }
            init_snap = dict(self._state)
            init_snap["history"] = list(self._state["history"])

        self._emit_snapshot(init_snap, force=True)

        done_evt = threading.Event()
        holder: Dict[str, str] = {}

        def _prog_cb(
            step: Optional[int] = None,
            detail: str = "",
            *,
            state: Optional[str] = None,
            total: Optional[int] = None,
            title: Optional[str] = None,
            percent: Optional[int] = None,
            history_item: Optional[str] = None,
        ) -> None:
            eff_state = state
            if eff_state is None and step is not None and int(step) > 0:
                eff_state = "running"
            self.update_progress(
                tid,
                state=eff_state,
                step=step,
                total=total,
                title=title,
                detail=detail,
                percent=percent,
                history_item=history_item,
            )

        def _worker() -> None:
            try:
                res = runner(_prog_cb)
                holder["result"] = str(res or "已完成")
                cancelled = bool(executor and getattr(executor, "cancel_event", None) and executor.cancel_event.is_set())
                if cancelled or "已中止" in holder["result"] or "紧急停止" in holder["result"]:
                    self.update_progress(
                        tid,
                        state="cancelled",
                        detail="任务已中止",
                        summary=holder["result"][:230],
                        history_item=f"[中止] {holder['result'][:60]}",
                        force=True,
                    )
                else:
                    self.update_progress(
                        tid,
                        state="done",
                        percent=100,
                        detail="已完成并验收",
                        summary=holder["result"][:230],
                        history_item=f"[完成] {holder['result'][:60]}",
                        force=True,
                    )
                if self._log_cb:
                    self._log_cb(f"[长任务完成 #{tid}] {holder['result']}", "ok")
            except Exception as exc:
                err_txt = str(exc)
                holder["error"] = err_txt
                self.update_progress(
                    tid,
                    state="error",
                    detail=f"异常: {err_txt[:96]}",
                    summary=err_txt[:230],
                    history_item=f"[失败] {err_txt[:60]}",
                    force=True,
                )
                if self._log_cb:
                    self._log_cb(f"[长任务失败 #{tid}] {err_txt}", "err")
            finally:
                done_evt.set()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        if done_evt.wait(timeout=max(0.5, float(sync_wait_sec))):
            if "error" in holder:
                raise RuntimeError(holder["error"])
            return holder.get("result") or "已完成"

        snap_now = self.get_snapshot()
        step_str = f"第{snap_now['step']}/{snap_now['total']}步" if snap_now["total"] > 0 else "执行中"
        return (
            f"已接手全自动后台执行「{goal[:36]}」（{step_str}：{snap_now['detail'] or snap_now['title']}），"
            "完成后会在双端屏幕展示并自动汇报结果，不会半途退出。"
        )
