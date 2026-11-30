"""
Local Computer-Use Sub-Agent for Glamor PC Control.

Runs the full screenshot/SoM + Windows UIA observation -> VLM/LLM ReAct loop
locally on Windows PC so ESP32 / XiaoZhi stays lightweight and text-only.
Supports both OpenAI-compatible (DeepSeek, OpenAI, Qwen-VL, etc.) and
Anthropic-compatible (Claude) BYOK endpoints using Python stdlib only.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple


AI_PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "DeepSeek 视觉 (deepseek-flash)": {
        "api_format": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
        "use_vision": True,
    },
    "DeepSeek 纯文本 UIA (deepseek-chat)": {
        "api_format": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "use_vision": False,
    },
    "Anthropic Claude (claude-3-7-sonnet)": {
        "api_format": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-3-7-sonnet-latest",
        "use_vision": True,
    },
    "OpenAI (gpt-4o)": {
        "api_format": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o",
        "use_vision": True,
    },
    "通义千问 Qwen-VL": {
        "api_format": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-max",
        "use_vision": True,
    },
    "自定义 (OpenAI / Anthropic)": {},
}

DEFAULT_AI_AGENT_CONFIG: Dict[str, Any] = {
    "preset": "DeepSeek 视觉 (deepseek-flash)",
    "api_format": "openai",
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-flash",
    "use_vision": True,
    "max_steps": 18,
}

_SYSTEM_PROMPT = (
    'Windows desktop + PowerShell + SolidWorks hybrid agent. Reply ONLY a single JSON object (no extra text): '
    '{"thought":"","action":"powershell|click_id|click_norm|type_id|type_text|hotkey|scroll|open_app|open_url|sw_action|wait|need_confirm|done",'
    '"id":1,"x":500,"y":500,"button":"left","text":"","press_enter":false,"delta":-5,"sw_op":"","sw_params":{},"actions":[],"summary":""}. '
    'ALWAYS prefer action="powershell" (put PowerShell script in "text") FIRST for files, folders, processes, system info, settings, apps, clipboard, text/data, or automation—it is 10x faster and exact. '
    'Use click_id/type_id (from UIA list) or click_norm(0..1000) ONLY when visual GUI clicking is truly needed. '
    'You may batch 2-4 deterministic consecutive steps in "actions":[{...},...] (e.g. click_id + type_text, or hotkey + type_text, or powershell + done) to minimize roundtrips. '
    'For SolidWorks 3D CAD tasks (box/cylinder/tube/hole/fillet/chamfer/gear/spring/inspect/view/save/export/auto_run), '
    'prefer action="sw_action" with sw_op & mm sw_params instead of clicking CAD menus; dismiss blocking popups with click_id/click_norm/hotkey. '
    'Verify outcome visually/via stdout before action="done". '
    'Use need_confirm before irreversible send/delete/payment actions. Keep summary concise Chinese (<60 chars).'
)


class VisionApiError(RuntimeError):
    def __init__(self, status: int, body: str):
        self.status = int(status)
        self.body = body
        super().__init__(f"HTTP {status}: {body[:240]}")


def _build_endpoint(base_url: str, api_format: str) -> str:
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        raw = "https://api.anthropic.com/v1" if api_format == "anthropic" else "https://api.deepseek.com/v1"
    parsed = urllib.parse.urlparse(raw)
    path = (parsed.path or "").rstrip("/")
    if api_format == "anthropic":
        if path.endswith("/messages"):
            return raw
        if path.endswith("/v1"):
            return raw + "/messages"
        return raw + ("/messages" if path else "/v1/messages")
    if path.endswith("/chat/completions"):
        return raw
    if path:
        return raw + "/chat/completions"
    return raw + "/v1/chat/completions"


def build_openai_payload(
    model: str,
    system_prompt: str,
    user_text: str,
    image_b64: Optional[str] = None,
    max_tokens: int = 450,
) -> Dict[str, Any]:
    if image_b64:
        user_content: Any = [
            {"type": "text", "text": user_text},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
            },
        ]
    else:
        user_content = user_text
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }


def build_anthropic_payload(
    model: str,
    system_prompt: str,
    user_text: str,
    image_b64: Optional[str] = None,
    max_tokens: int = 450,
) -> Dict[str, Any]:
    blocks: List[Dict[str, Any]] = []
    if image_b64:
        blocks.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": image_b64,
                },
            }
        )
    blocks.append({"type": "text", "text": user_text})
    return {
        "model": model,
        "system": system_prompt,
        "max_tokens": max_tokens,
        "temperature": 0.1,
        "messages": [
            {"role": "user", "content": blocks if image_b64 else user_text},
        ],
    }


_PREFER_DIRECT = False
_DEEPSEEK_NO_THINK_OK = True
_CONN_POOL_LOCK = threading.Lock()
_CONN_POOL: Dict[Tuple[str, str, int], http.client.HTTPConnection] = {}


def _get_pooled_conn(scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    key = (scheme, host, port)
    with _CONN_POOL_LOCK:
        conn = _CONN_POOL.pop(key, None)
    if conn is not None:
        conn.timeout = timeout
        if getattr(conn, "sock", None) is not None:
            try:
                conn.sock.settimeout(timeout)
                return conn
            except OSError:
                pass
        try:
            conn.close()
        except Exception:
            pass
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _return_pooled_conn(scheme: str, host: str, port: int, conn: http.client.HTTPConnection) -> None:
    if getattr(conn, "sock", None) is None:
        return
    key = (scheme, host, port)
    with _CONN_POOL_LOCK:
        old = _CONN_POOL.get(key)
        _CONN_POOL[key] = conn
    if old is not None and old is not conn:
        try:
            old.close()
        except Exception:
            pass


def _post_keepalive(url: str, data: bytes, headers: Dict[str, str], timeout: float) -> bytes:
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "https").lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    last_exc: Optional[Exception] = None
    for attempt in range(2):
        conn = _get_pooled_conn(scheme, host, port, timeout)
        try:
            conn.request("POST", path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status >= 400:
                try:
                    conn.close()
                except Exception:
                    pass
                raise VisionApiError(resp.status, raw.decode("utf-8", errors="replace"))
            conn_hdr = (resp.getheader("Connection") or "").lower()
            if "close" in conn_hdr:
                conn.close()
            else:
                _return_pooled_conn(scheme, host, port, conn)
            return raw
        except VisionApiError:
            raise
        except (http.client.HTTPException, OSError, ssl.SSLError) as exc:
            last_exc = exc
            try:
                conn.close()
            except Exception:
                pass
            if attempt == 0:
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _urlopen_smart(url: str, data: bytes, headers: Dict[str, str], timeout: float) -> bytes:
    global _PREFER_DIRECT
    has_proxy = bool(urllib.request.getproxies())

    if _PREFER_DIRECT or not has_proxy:
        try:
            return _post_keepalive(url, data, headers, timeout)
        except VisionApiError:
            raise
        except (http.client.HTTPException, OSError, ssl.SSLError):
            if not has_proxy:
                time.sleep(0.25)
                return _post_keepalive(url, data, headers, timeout)

    def _mk() -> urllib.request.Request:
        return urllib.request.Request(url, data=data, headers=dict(headers), method="POST")

    for retry in range(2):
        try:
            if _PREFER_DIRECT:
                return _post_keepalive(url, data, headers, timeout)
            try:
                with urllib.request.urlopen(_mk(), timeout=timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, http.client.HTTPException, OSError):
                _PREFER_DIRECT = True
                return _post_keepalive(url, data, headers, timeout)
        except (urllib.error.HTTPError, VisionApiError):
            raise
        except (http.client.HTTPException, OSError):
            if retry == 1:
                raise
            time.sleep(0.25)
    raise RuntimeError("HTTP request failed")


def _call_chat_api(
    cfg: Dict[str, Any],
    system_prompt: str,
    user_text: str,
    image_b64: Optional[str] = None,
    max_tokens: int = 1500,
    timeout: float = 28.0,
    allow_reasoning_fallback: bool = True,
    disable_thinking: bool = True,
) -> str:
    global _DEEPSEEK_NO_THINK_OK
    api_format = str(cfg.get("api_format") or "openai").strip().lower()
    if api_format not in ("openai", "anthropic"):
        api_format = "openai"
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise ValueError("未填写 API Key，请在 G'lamor「4. 小智 PC 控制」中配置本地 AI 代理 API Key。")
    model = str(cfg.get("model") or "").strip()
    if not model:
        model = "claude-3-7-sonnet-latest" if api_format == "anthropic" else "deepseek-flash"
    base_url = str(cfg.get("base_url") or "")
    endpoint = _build_endpoint(base_url, api_format)

    if api_format == "anthropic":
        payload = build_anthropic_payload(model, system_prompt, user_text, image_b64=image_b64, max_tokens=max_tokens)
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Connection": "keep-alive",
            "User-Agent": "Glamor/1.0",
        }
    else:
        payload = build_openai_payload(model, system_prompt, user_text, image_b64=image_b64, max_tokens=max_tokens)
        is_ds = ("deepseek" in base_url.lower() or "deepseek" in model.lower())
        if disable_thinking and is_ds and _DEEPSEEK_NO_THINK_OK:
            payload["thinking"] = {"type": "disabled"}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Connection": "keep-alive",
            "User-Agent": "Glamor/1.0",
        }

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        raw = _urlopen_smart(endpoint, body_bytes, headers, timeout=timeout).decode("utf-8", errors="replace")
    except (urllib.error.HTTPError, VisionApiError) as e:
        if isinstance(e, VisionApiError):
            code = e.status
            err_body = e.body
        else:
            code = e.code
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = str(e)
        if code in (400, 422) and "thinking" in payload and "thinking" in err_body.lower():
            _DEEPSEEK_NO_THINK_OK = False
            payload.pop("thinking", None)
            retry_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                raw = _urlopen_smart(endpoint, retry_bytes, headers, timeout=timeout).decode("utf-8", errors="replace")
            except (urllib.error.HTTPError, VisionApiError) as e2:
                if isinstance(e2, VisionApiError):
                    raise VisionApiError(e2.status, e2.body) from e2
                raise VisionApiError(e2.code, err_body) from e2
        else:
            raise VisionApiError(code, err_body) from e

    data = json.loads(raw)
    if api_format == "anthropic":
        parts = []
        for blk in data.get("content", []) or []:
            if isinstance(blk, dict) and blk.get("type") == "text":
                parts.append(str(blk.get("text", "")))
        return "\n".join(parts).strip()

    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = msg.get("content", "")
        if isinstance(content, list):
            text_out = "\n".join(str(x.get("text", "")) for x in content if isinstance(x, dict)).strip()
        else:
            text_out = str(content or "").strip()
        if not text_out and msg.get("reasoning_content"):
            if not allow_reasoning_fallback:
                raise RuntimeError("模型推理思考耗尽长度，未输出最终代码，请简化指令或重试")
            text_out = str(msg.get("reasoning_content")).strip()
        return text_out
    raise RuntimeError(f"模型返回格式异常: {raw[:200]}")


def _is_vision_unsupported_error(exc: Exception) -> bool:
    txt = str(exc).lower()
    if isinstance(exc, VisionApiError):
        txt = (exc.body or "").lower() + " " + txt
    hints = (
        "image_url",
        "image",
        "vision",
        "multimodal",
        "unknown variant",
        "content must be a string",
        "expected a string",
        "does not support image",
    )
    return any(h in txt for h in hints)


def extract_action_json(raw_text: str) -> Dict[str, Any]:
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("模型返回空内容")
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.DOTALL | re.IGNORECASE)
    if m:
        txt = m.group(1).strip()
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        obj = json.loads(txt[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"无法解析模型动作 JSON: {raw_text[:180]}")


def test_ai_connection(cfg: Dict[str, Any]) -> Tuple[bool, str]:
    merged = dict(DEFAULT_AI_AGENT_CONFIG)
    merged.update(cfg or {})
    try:
        reply = _call_chat_api(
            merged,
            system_prompt="You are a connectivity probe.",
            user_text="Reply with OK only.",
            image_b64=None,
            max_tokens=256,
            timeout=15.0,
        )
        return True, f"连接成功 ({merged.get('api_format')}/{merged.get('model')}): {reply[:60]}"
    except Exception as exc:
        return False, f"连接失败: {exc}"


class LocalComputerUseAgent:
    """Runs multi-step Computer Use loop on Windows PC using UIA + optional SoM vision."""

    def __init__(
        self,
        cfg: Optional[Dict[str, Any]] = None,
        log_cb: Optional[Callable[[str, str], None]] = None,
    ):
        self.cfg = dict(DEFAULT_AI_AGENT_CONFIG)
        if isinstance(cfg, dict):
            self.cfg.update(cfg)
        self._log_cb = log_cb

    def _log(self, msg: str, tag: str = "cmd") -> None:
        if self._log_cb:
            self._log_cb(msg, tag)

    def run_task(
        self,
        goal: str,
        executor: Any,
        perm_mode: str = "partial",
        progress_cb: Optional[Callable[[int, str], None]] = None,
    ) -> str:
        from .pc_agent import (
            is_destructive_shell_cmd,
            norm_to_screen_xy,
            win32_inspect_and_capture_som,
            win32_inspect_ui,
            win32_send_hotkey,
            win32_type_text,
        )

        api_key = str(self.cfg.get("api_key") or "").strip()
        if not api_key:
            return "未配置本地 AI 视觉代理 API Key。请在电脑端 G'lamor「4. 小智 PC 控制」中填写 DeepSeek / OpenAI / Claude API Key。"

        max_steps = max(1, min(30, int(self.cfg.get("max_steps") or 18)))
        use_vision = bool(self.cfg.get("use_vision", True))
        executor.clear_cancel()

        history: List[str] = []
        last_action_sig = ""
        repeat_count = 0

        self._log(f"[AI代理] 开始任务(最多{max_steps}步, 视觉={'开' if use_vision else '纯UIA'}, PowerShell优先): {goal}", "cmd")

        def _run_ps(script_text: str) -> str:
            ps_cmd = (script_text or "").strip()
            if not ps_cmd:
                raise ValueError("powershell 命令为空")
            if perm_mode != "full" and is_destructive_shell_cmd(ps_cmd):
                return f"__NEED_CONFIRM__:高危 PowerShell 操作: {ps_cmd[:60]}"
            ps_script = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + ps_cmd
            kw: Dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 12.0,
            }
            if os.name == "nt":
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                **kw,
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            combined = out if not err else (f"{out}\n[stderr] {err}" if out else f"[stderr] {err}")
            if proc.returncode != 0 and not combined:
                combined = f"退出码: {proc.returncode}"
            return (combined or "执行完成(无输出)")[:500]

        def _exec_one(step_num: int, item: Dict[str, Any]) -> Tuple[str, str, bool]:
            """Execute a single parsed action dict. Returns (status_kind, result_text, needs_fresh_screen)."""
            act = str(item.get("action") or "").strip().lower()
            if act == "shell":
                act = "powershell"
            thought = str(item.get("thought") or "")[:90]
            summary = str(item.get("summary") or "").strip()

            if act == "done":
                return "done", summary or "已完成桌面自动化任务。", False
            if act == "need_confirm":
                if perm_mode == "full":
                    return "skip", "模型请求确认但当前为完全权限，请直接执行", False
                return "confirm", f"【需要用户确认】{summary or thought}。若确认继续，请直接告诉小智确认执行。", False

            if act == "powershell":
                ps_text = str(item.get("text") or item.get("command") or "")
                res = _run_ps(ps_text)
                if res.startswith("__NEED_CONFIRM__:"):
                    return "confirm", f"【需要用户确认】{res[17:]}。若确认继续，请直接告诉小智确认执行。", False
                return "ok", res, False
            if act == "click_id":
                res = executor._tool_click_element({"target": str(item.get("id", "")), "button": item.get("button", "left")})
                time.sleep(0.05)
                return "ok", res, False
            if act == "click_norm":
                px, py = norm_to_screen_xy(float(item.get("x", 500)), float(item.get("y", 500)))
                res = executor._tool_input_control({"action": "mouse_click", "x": px, "y": py, "button": item.get("button", "left")})
                time.sleep(0.05)
                return "ok", res, False
            if act == "type_id":
                res = executor._tool_type_element({
                    "target": str(item.get("id", "")),
                    "text": str(item.get("text", "")),
                    "press_enter": bool(item.get("press_enter", False)),
                })
                time.sleep(0.05)
                return "ok", res, False
            if act == "type_text":
                txt = str(item.get("text") or "")
                win32_type_text(txt, press_enter=bool(item.get("press_enter", False)))
                time.sleep(0.05)
                return "ok", f"输入 {len(txt)} 字符", False
            if act == "hotkey":
                keys = str(item.get("text") or "")
                win32_send_hotkey(keys)
                time.sleep(0.05)
                return "ok", f"热键 {keys}", False
            if act == "scroll":
                delta = int(item.get("delta", -5))
                res = executor._tool_input_control({"action": "mouse_scroll", "scroll": delta})
                time.sleep(0.04)
                return "ok", res, False
            if act == "open_app":
                res = executor._tool_app_control({"action": "open", "target": str(item.get("text") or "")})
                time.sleep(0.30)
                return "ok", res, True
            if act == "open_url":
                res = executor._tool_browser_control({"action": "open_url", "target": str(item.get("text") or "")})
                time.sleep(0.35)
                return "ok", res, True
            if act == "sw_action":
                sw_op = str(item.get("sw_op") or item.get("text") or "inspect").strip()
                sw_params = item.get("sw_params")
                sw_args: Dict[str, Any] = dict(sw_params) if isinstance(sw_params, dict) else {}
                sw_args["action"] = sw_op
                if sw_op.lower() in ("plan", "ai_model", "auto_run", "auto_execute") and not sw_args.get("goal"):
                    sw_args["goal"] = str(item.get("text") or goal)
                if hasattr(executor, "execute_solidworks_sync"):
                    res = executor.execute_solidworks_sync(sw_args)
                else:
                    from .sw_agent import execute_solidworks_action

                    res = execute_solidworks_action(sw_args, ai_cfg=self.cfg, log_cb=self._log_cb)
                time.sleep(0.15)
                return "ok", res, False
            if act == "wait":
                time.sleep(0.45)
                return "ok", "等待界面刷新", True
            return "ok", f"忽略未知动作 {act}", False

        for step in range(1, max_steps + 1):
            if executor.check_failsafe():
                return "AI 桌面任务已紧急停止（检测到手动停止或鼠标移至左上角急停区）。"
            if progress_cb:
                progress_cb(step, "采集桌面状态")

            img_b64: Optional[str] = None
            if use_vision:
                try:
                    win_info, elements, img_b64 = win32_inspect_and_capture_som(
                        max_items=28, max_width=840, quality=55
                    )
                    executor._ui_elements_cache = {int(el["id"]): el for el in elements if "id" in el}
                except Exception as exc:
                    win_info, elements = {"title": "", "process": "", "sw": 1920, "sh": 1080}, []
                    self._log(f"[AI代理] 截屏/UIA采集异常: {exc}", "warn")
            else:
                try:
                    win_info, elements = win32_inspect_ui(max_items=28)
                    executor._ui_elements_cache = {int(el["id"]): el for el in elements if "id" in el}
                except Exception as exc:
                    win_info, elements = {"title": "", "process": "", "sw": 1920, "sh": 1080}, []
                    self._log(f"[AI代理] UIA读取异常: {exc}", "warn")

            uia_lines = [
                f"[{el['id']}] {el['name']} ({el['role']}) @norm({el['nx']},{el['ny']})"
                for el in elements
            ]
            hist_txt = "\n".join(f"- {h}" for h in history[-6:]) if history else "(无)"
            user_prompt = (
                f"用户目标: {goal}\n"
                f"当前第 {step}/{max_steps} 步\n"
                f"当前活动窗口: {win_info.get('title') or '(无标题)'} ({win_info.get('process') or 'app'}), "
                f"屏幕 {win_info.get('sw', 1920)}x{win_info.get('sh', 1080)}\n"
                f"最近执行历史:\n{hist_txt}\n\n"
                f"当前窗口可交互 UIA 控件 ({len(elements)}个):\n"
                + ("\n".join(uia_lines) if uia_lines else "(未检测到标准 UIA 控件，可优先使用 powershell 或快捷键/click_norm)")
            )

            try:
                raw_reply = _call_chat_api(
                    self.cfg,
                    system_prompt=_SYSTEM_PROMPT,
                    user_text=user_prompt,
                    image_b64=img_b64,
                    max_tokens=560,
                    timeout=14.0 if img_b64 else 20.0,
                )
            except Exception as exc:
                if img_b64:
                    if _is_vision_unsupported_error(exc):
                        use_vision = False
                        self._log(f"[AI代理] 模型 {self.cfg.get('model')} 不支持图片输入，自动切换纯 UIA 文本闭环", "warn")
                    else:
                        self._log(f"[AI代理] 看图请求异常({type(exc).__name__})，本步改用纯 UIA 控件树快速继续", "warn")
                    try:
                        raw_reply = _call_chat_api(
                            self.cfg,
                            system_prompt=_SYSTEM_PROMPT,
                            user_text=user_prompt,
                            image_b64=None,
                            max_tokens=560,
                            timeout=18.0,
                        )
                    except Exception as exc2:
                        return f"AI 代理调用第 {step} 步纯 UIA 回退接口失败: {exc2}"
                else:
                    return f"AI 代理调用第 {step} 步接口失败: {exc}"

            try:
                cmd = extract_action_json(raw_reply)
            except Exception as exc:
                return f"AI 代理第 {step} 步解析失败: {exc}"

            raw_batch = cmd.get("actions")
            if isinstance(raw_batch, list) and len(raw_batch) > 0:
                batch_items: List[Dict[str, Any]] = [x for x in raw_batch[:4] if isinstance(x, dict)]
                if not batch_items:
                    batch_items = [cmd]
            else:
                batch_items = [cmd]

            top_thought = str(cmd.get("thought") or "")[:90]
            top_summary = str(cmd.get("summary") or "").strip()

            # Repeat detection on whole batch signature
            sig_parts = []
            for it in batch_items:
                it_act = str(it.get("action") or "").strip().lower()
                sw_sig = f":{it.get('sw_op')}:{json.dumps(it.get('sw_params') or {}, sort_keys=True, ensure_ascii=False)}" if it_act == "sw_action" else ""
                sig_parts.append(f"{it_act}:{it.get('id')}:{it.get('x')}:{it.get('y')}:{it.get('text')}{sw_sig}")
            sig = "|".join(sig_parts)
            if sig == last_action_sig:
                repeat_count += 1
                if repeat_count >= 2:
                    return f"AI 代理检测到连续重复动作({sig_parts[0].split(':')[0]})无进展，已提前中止。当前窗口: {win_info.get('title', '')}"
            else:
                last_action_sig = sig
                repeat_count = 0

            for b_idx, item in enumerate(batch_items):
                if executor.check_failsafe():
                    return "AI 桌面任务已紧急停止。"
                act = str(item.get("action") or "").strip().lower()
                if act == "shell":
                    act = "powershell"
                if not item.get("summary") and top_summary:
                    item = dict(item, summary=top_summary)
                if not item.get("thought") and top_thought:
                    item = dict(item, thought=top_thought)

                item_thought = str(item.get("thought") or top_thought)[:60]
                self._log(f"[AI代理 #{step}.{b_idx + 1}] {act}: {item_thought}", "cmd")
                if progress_cb:
                    progress_cb(step, f"执行 {act}: {item_thought[:32]}")

                try:
                    kind, res, need_refresh = _exec_one(step, item)
                except Exception as exc:
                    err_msg = str(exc)
                    history.append(f"step{step} {act} 失败 -> {err_msg}")
                    if progress_cb:
                        progress_cb(step, f"失败 {act}: {err_msg[:36]}")
                    break

                if kind == "done":
                    if progress_cb:
                        progress_cb(step, f"[看屏验收] {res}")
                    return res
                if kind == "confirm":
                    return res
                if kind == "skip":
                    history.append(f"step{step}: {res}")
                    continue

                history.append(f"step{step} {act} -> {res[:120]}")
                if progress_cb:
                    progress_cb(step, f"完成 {act}: {res[:42]}")
                if need_refresh:
                    break

        return f"已完成 {max_steps} 步桌面操作（{history[-1] if history else '已执行'}），如需继续请告诉我。"
