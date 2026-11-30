"""
Non-focus-stealing Windows Desktop Floating Progress Overlay for Glamor.

Displays live task state (started / step k of N / verifying / done / error),
progress bar, current detail, recent step history, and a Cancel button in the
top-right corner of the primary monitor without interrupting SolidWorks or
UIA/SoM Computer Use automation.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Any, Callable, Dict, Optional

OVERLAY_WINDOW_TITLE = "GlamTaskOverlay"

_PHASE_META: Dict[str, tuple[str, str]] = {
    "idle": ("未开始", "#64748B"),
    "started": ("已开始", "#38BDF8"),
    "running": ("执行中", "#14B8A6"),
    "verifying": ("看屏验收", "#F59E0B"),
    "done": ("已完成", "#22C55E"),
    "error": ("执行异常", "#EF4444"),
    "cancelled": ("已中止", "#94A3B8"),
}


class GlamTaskOverlay:
    """Top-right non-activating floating progress card driven by PcTaskManager."""

    def __init__(
        self,
        on_cancel: Optional[Callable[[], None]] = None,
        tk_root: Any = None,
    ) -> None:
        self._on_cancel = on_cancel
        self._tk_root = tk_root
        self._lock = threading.Lock()
        self._latest: Optional[Dict[str, Any]] = None
        self._win: Any = None
        self._widgets: Dict[str, Any] = {}
        self._hide_after_id: Any = None
        self._standalone_thread: Optional[threading.Thread] = None
        self._standalone_root: Any = None
        self._closed = False
        self._hidden_task_id: int = -1

    def attach_tk_root(self, root: Any) -> None:
        self._tk_root = root

    def update_state(self, snap: Dict[str, Any]) -> None:
        if self._closed or os.environ.get("GLAM_DISABLE_OVERLAY") == "1":
            return
        with self._lock:
            self._latest = dict(snap)
            tid = int(snap.get("task_id") or 0)
            st = str(snap.get("state") or "idle")
            if st in ("started", "running", "verifying"):
                self._hidden_task_id = -1
            elif tid == self._hidden_task_id:
                return

        root = self._tk_root or self._standalone_root
        if root is not None:
            try:
                root.after(0, self._render_latest)
            except Exception:
                pass
            return

        if st != "idle":
            self._ensure_standalone_tk()

    def close(self) -> None:
        self._closed = True
        root = self._tk_root or self._standalone_root
        if root is not None:
            try:
                root.after(0, self._destroy_window)
            except Exception:
                pass

    def _ensure_standalone_tk(self) -> None:
        with self._lock:
            if self._standalone_thread is not None and self._standalone_thread.is_alive():
                return

            def _tk_loop() -> None:
                try:
                    import tkinter as tk

                    r = tk.Tk()
                    r.withdraw()
                    self._standalone_root = r
                    r.after(40, self._render_latest)
                    r.mainloop()
                except Exception:
                    self._standalone_root = None

            t = threading.Thread(target=_tk_loop, daemon=True)
            self._standalone_thread = t
            t.start()

    def _destroy_window(self) -> None:
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._widgets.clear()
        if self._standalone_root is not None:
            try:
                self._standalone_root.quit()
            except Exception:
                pass
            self._standalone_root = None

    def _apply_win32_noactivate(self, win: Any) -> None:
        if os.name != "nt":
            return
        try:
            win.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_TOPMOST = 0x00000008
            WS_EX_NOACTIVATE = 0x08000000
            SWP_NOSIZE = 0x0001
            SWP_NOMOVE = 0x0002
            SWP_NOACTIVATE = 0x0010
            SWP_SHOWWINDOW = 0x0040
            ex = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ex |= WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
            ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            # Exclude floating overlay from screen captures (Win10 2004+/Win11) so it never obscures SoM VLM checks.
            try:
                WDA_EXCLUDEFROMCAPTURE = 0x00000011
                ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass
        except Exception:
            pass

    def _ensure_window(self) -> bool:
        if self._win is not None:
            return True
        root = self._tk_root or self._standalone_root
        if root is None:
            return False
        try:
            import tkinter as tk
            from tkinter import ttk

            w = tk.Toplevel(root)
            w.title(OVERLAY_WINDOW_TITLE)
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            try:
                w.attributes("-alpha", 0.94)
            except Exception:
                pass
            w.configure(bg="#0F172A", highlightbackground="#14B8A6", highlightthickness=1)

            width, height = 356, 178
            sw = w.winfo_screenwidth()
            x = max(16, sw - width - 22)
            y = 22
            w.geometry(f"{width}x{height}+{x}+{y}")

            top = tk.Frame(w, bg="#0F172A")
            top.pack(fill="x", padx=12, pady=(10, 4))

            dot = tk.Label(top, text="●", bg="#0F172A", fg="#38BDF8", font=("Microsoft YaHei UI", 10, "bold"))
            dot.pack(side="left")

            phase_lbl = tk.Label(
                top, text="Glam · 已开始", bg="#0F172A", fg="#F8FAFC", font=("Microsoft YaHei UI", 10, "bold")
            )
            phase_lbl.pack(side="left", padx=(6, 0))

            btn_close = tk.Button(
                top,
                text="×",
                bg="#1E293B",
                fg="#CBD5E1",
                bd=0,
                padx=6,
                pady=0,
                takefocus=0,
                command=self._on_dismiss_click,
            )
            btn_close.pack(side="right")

            btn_stop = tk.Button(
                top,
                text="中止",
                bg="#7F1D1D",
                fg="#FEE2E2",
                bd=0,
                padx=8,
                pady=1,
                font=("Microsoft YaHei UI", 8, "bold"),
                takefocus=0,
                command=self._on_stop_click,
            )
            btn_stop.pack(side="right", padx=(0, 6))

            elapsed_lbl = tk.Label(top, text="0.0s", bg="#0F172A", fg="#94A3B8", font=("Consolas", 9))
            elapsed_lbl.pack(side="right", padx=(0, 8))

            title_lbl = tk.Label(
                w,
                text="",
                bg="#0F172A",
                fg="#E2E8F0",
                anchor="w",
                justify="left",
                font=("Microsoft YaHei UI", 9, "bold"),
            )
            title_lbl.pack(fill="x", padx=12, pady=(0, 4))

            pbar = ttk.Progressbar(w, orient="horizontal", mode="determinate", maximum=100, value=0)
            pbar.pack(fill="x", padx=12, pady=(0, 6))

            detail_lbl = tk.Label(
                w,
                text="",
                bg="#0F172A",
                fg="#38BDF8",
                anchor="w",
                justify="left",
                wraplength=330,
                font=("Microsoft YaHei UI", 9),
            )
            detail_lbl.pack(fill="x", padx=12, pady=(0, 4))

            hist_lbl = tk.Label(
                w,
                text="",
                bg="#1E293B",
                fg="#94A3B8",
                anchor="nw",
                justify="left",
                wraplength=324,
                padx=6,
                pady=4,
                font=("Microsoft YaHei UI", 8),
            )
            hist_lbl.pack(fill="both", expand=True, padx=12, pady=(0, 10))

            self._win = w
            self._widgets = {
                "dot": dot,
                "phase": phase_lbl,
                "btn_stop": btn_stop,
                "elapsed": elapsed_lbl,
                "title": title_lbl,
                "pbar": pbar,
                "detail": detail_lbl,
                "hist": hist_lbl,
            }
            self._apply_win32_noactivate(w)
            return True
        except Exception:
            return False

    def _on_stop_click(self) -> None:
        if self._on_cancel:
            try:
                self._on_cancel()
            except Exception:
                pass

    def _on_dismiss_click(self) -> None:
        with self._lock:
            if self._latest:
                self._hidden_task_id = int(self._latest.get("task_id") or 0)
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def _render_latest(self) -> None:
        if self._closed:
            return
        with self._lock:
            snap = dict(self._latest) if self._latest else None
        if not snap:
            return
        st = str(snap.get("state") or "idle")
        if st == "idle":
            if self._win is not None:
                try:
                    self._win.withdraw()
                except Exception:
                    pass
            return

        if not self._ensure_window():
            return

        root = self._tk_root or self._standalone_root
        if self._hide_after_id is not None and root is not None:
            try:
                root.after_cancel(self._hide_after_id)
            except Exception:
                pass
            self._hide_after_id = None

        w = self._win
        try:
            w.deiconify()
            self._apply_win32_noactivate(w)
        except Exception:
            pass

        label, color = _PHASE_META.get(st, ("执行中", "#14B8A6"))
        step = int(snap.get("step") or 0)
        total = int(snap.get("total") or 0)
        pct = int(snap.get("percent") or 0)
        step_txt = f" {step}/{total}" if (total > 0 and step > 0) else ""
        try:
            w.configure(highlightbackground=color)
            self._widgets["dot"].configure(fg=color)
            self._widgets["phase"].configure(text=f"Glam · {label}{step_txt} ({pct}%)")
            self._widgets["elapsed"].configure(text=f"{float(snap.get('elapsed_sec') or 0.0):.1f}s")
            self._widgets["title"].configure(text=str(snap.get("title") or snap.get("goal") or "")[:44])
            self._widgets["pbar"]["value"] = pct
            body_txt = str(snap.get("summary") or snap.get("detail") or "")
            self._widgets["detail"].configure(text=body_txt[:96], fg=color if st in ("done", "error", "verifying") else "#CBD5E1")
            hist = list(snap.get("history") or [])[-3:]
            self._widgets["hist"].configure(text="\n".join(hist) if hist else "等待步骤记录...")
            if snap.get("running"):
                self._widgets["btn_stop"].pack(side="right", padx=(0, 6))
            else:
                self._widgets["btn_stop"].pack_forget()
                hold_ms = 12000 if st in ("done", "cancelled") else 18000
                if root is not None:
                    self._hide_after_id = root.after(hold_ms, self._on_dismiss_click)
        except Exception:
            pass
