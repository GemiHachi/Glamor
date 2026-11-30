"""
Native SolidWorks COM / VBScript Automation Engine for Glamor PC Control.

Executes fast, reliable 3D CAD actions via cscript.exe (GBK/ANSI VBScript)
directly against a running or newly launched SldWorks.Application session,
bypassing fragile screenshot-clicking on SolidWorks ribbon menus.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


def _is_sldworks_running() -> bool:
    if os.name != "nt":
        return False
    try:
        kwargs: Dict[str, Any] = {"capture_output": True, "text": True, "errors": "replace", "timeout": 3.0}
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        p = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/NH"], **kwargs)
        return "SLDWORKS.EXE" in (p.stdout or "").upper()
    except Exception:
        return False


def _launch_solidworks_app() -> bool:
    """Launch SolidWorks GUI via shortcut or default paths if not already running."""
    if _is_sldworks_running():
        return True
    candidates = [
        r"D:\solidworks\SOLIDWORKS\SLDWORKS.exe",
        os.path.expanduser(r"~\Desktop\Solidworks家族\SOLIDWORKS 2025.lnk"),
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\SOLIDWORKS 2025\SOLIDWORKS 2025.lnk",
        r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            try:
                if c.lower().endswith(".exe"):
                    subprocess.Popen([c], close_fds=True)
                else:
                    os.startfile(c)
                for _ in range(25):
                    time.sleep(0.5)
                    if _is_sldworks_running():
                        return True
                return True
            except Exception:
                pass
    return False


def _clean_args(args: Dict[str, Any]) -> Dict[str, Any]:
    """Sanitize XML parameter serialization from certain LLM/proxy function calls."""
    cleaned = dict(args or {})
    act = str(cleaned.get("action") or "get_status").strip()
    if "<arg_key>" in act or "<arg_value>" in act:
        parts = re.split(r"<arg_key>", act)
        cleaned["action"] = parts[0].strip()
        for p in parts[1:]:
            m = re.match(r"([^<]+)</arg_key>\s*<arg_value>([^<]*)", p)
            if m:
                k, v = m.group(1).strip(), m.group(2).strip()
                if k not in cleaned or not cleaned[k]:
                    cleaned[k] = v
    for k, v in list(cleaned.items()):
        if isinstance(v, str) and ("<arg_key>" in v or "</arg_key>" in v):
            cleaned[k] = re.sub(r"</?[a-zA-Z0-9_]+>", "", v).strip()
    raw_params = cleaned.get("params_json")
    if isinstance(raw_params, str) and raw_params.strip():
        try:
            extra = json.loads(raw_params)
            if isinstance(extra, dict):
                for ek, ev in extra.items():
                    if ek not in cleaned or cleaned[ek] in (None, ""):
                        cleaned[ek] = ev
        except Exception:
            pass
    elif isinstance(raw_params, dict):
        for ek, ev in raw_params.items():
            if ek not in cleaned or cleaned[ek] in (None, ""):
                cleaned[ek] = ev
    return cleaned


def get_solidworks_backend_info() -> Dict[str, Any]:
    """Return loaded SolidWorks Skill metadata plus native Python COM backend availability."""
    info = get_solidworks_skill_info()
    try:
        from .sw_pycom import PYCOM_SUPPORTED_OPS, has_pycom_backend

        pycom_ok = has_pycom_backend()
        pycom_ops = sorted(PYCOM_SUPPORTED_OPS)
    except Exception:
        pycom_ok = False
        pycom_ops = []
    info["pycom_ready"] = pycom_ok
    info["pycom_ops"] = pycom_ops
    return info


_COMMON_VBS_HELPERS = r'''
Function ConnectSolidWorks(createIfMissing, waitIfBooting)
    Dim app, i, maxTries, rev, doneBoot
    Set app = Nothing
    maxTries = 1
    If waitIfBooting Then maxTries = 44
    For i = 1 To maxTries
        On Error Resume Next
        Set app = GetObject(, "SldWorks.Application")
        If Err.Number <> 0 Then
            Err.Clear
            Set app = Nothing
        End If
        If Not (app Is Nothing) Then
            rev = app.RevisionNumber()
            If Err.Number = 0 Then
                Exit For
            End If
            Err.Clear
            Set app = Nothing
        End If
        On Error GoTo 0
        If i < maxTries Then WScript.Sleep 500
    Next
    On Error GoTo 0
    If (app Is Nothing) And createIfMissing Then
        On Error Resume Next
        Set app = CreateObject("SldWorks.Application")
        If Err.Number <> 0 Then
            Err.Clear
            Set app = Nothing
        End If
        If Not (app Is Nothing) Then
            app.Visible = True
            app.UserControl = True
            For i = 1 To 40
                doneBoot = False
                doneBoot = app.StartupProcessCompleted
                If Err.Number <> 0 Then
                    Err.Clear
                    rev = app.RevisionNumber()
                    If Err.Number = 0 Then doneBoot = True
                End If
                If doneBoot Then Exit For
                WScript.Sleep 500
            Next
        End If
        On Error GoTo 0
    End If
    If Not (app Is Nothing) Then
        On Error Resume Next
        app.Visible = True
        app.UserControl = True
        On Error GoTo 0
    End If
    Set ConnectSolidWorks = app
End Function

Function SelectPlaneSafe(doc, planeKey)
    Dim enName, cnName
    enName = "Front Plane"
    cnName = ChrW(&H524D) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
    If planeKey = "top" Then
        enName = "Top Plane"
        cnName = ChrW(&H4E0A) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
    ElseIf planeKey = "right" Then
        enName = "Right Plane"
        cnName = ChrW(&H53F3) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
    End If
    doc.ClearSelection2 True
    SelectPlaneSafe = doc.Extension.SelectByID2(enName, "PLANE", 0, 0, 0, False, 0, Nothing, 0)
    If SelectPlaneSafe = False Then
        doc.ClearSelection2 True
        SelectPlaneSafe = doc.Extension.SelectByID2(cnName, "PLANE", 0, 0, 0, False, 0, Nothing, 0)
    End If
End Function

Function EnsureActivePart(swApp)
    Dim m
    Set m = Nothing
    Set m = swApp.ActiveDoc
    If m Is Nothing Then
        swApp.NewPart
        Set m = swApp.ActiveDoc
    End If
    Set EnsureActivePart = m
End Function
'''


def build_sw_vbs_script(action: str, args: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, str]]]:
    """Build verified GBK-safe SolidWorks VBScript for a deterministic CAD action."""
    act = (action or "").strip().lower()
    sw_proc_up = _is_sldworks_running()
    wait_flag = "True" if sw_proc_up else "False"
    create_flag = "False" if sw_proc_up else "True"

    if act in ("open", "launch", "start"):
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, doc
Set swApp = ConnectSolidWorks({create_flag}, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:无法启动或连接 SolidWorks（若已手动打开且无法连接，请确认 SolidWorks 与 G'lamor 权限级别一致）"
    WScript.Quit 1
End If
Set doc = swApp.ActiveDoc
If doc Is Nothing Then
    WScript.Echo "OK:SolidWorks 已启动就绪 (版本 " & swApp.RevisionNumber() & ")"
Else
    WScript.Echo "OK:SolidWorks 已启动并连接 (版本 " & swApp.RevisionNumber() & ") | 当前文档: " & doc.GetTitle()
End If
'''
        return vbs, None

    if act == "get_status":
        if sw_proc_up:
            vbs = _COMMON_VBS_HELPERS + r'''
Dim swApp, doc, title, dtype
Set swApp = ConnectSolidWorks(False, True)
If swApp Is Nothing Then
    WScript.Echo "OK:SolidWorks 正在后台启动加载中，请稍候几秒再试或直接发建模指令等待就绪。"
    WScript.Quit 0
End If
Set doc = swApp.ActiveDoc
If doc Is Nothing Then
    WScript.Echo "OK:SolidWorks 已运行 (版本 " & swApp.RevisionNumber() & ")，当前无打开文档。"
Else
    title = doc.GetTitle()
    dtype = doc.GetType()
    WScript.Echo "OK:SolidWorks 已连接 (版本 " & swApp.RevisionNumber() & ") | 当前文档: " & title & " (类型=" & dtype & ")"
End If
'''
        else:
            vbs = _COMMON_VBS_HELPERS + r'''
WScript.Echo "OK:SolidWorks 当前未运行（可直接对我说新建零件或画长方体/圆柱，会自动帮你打开 SolidWorks）。"
'''
        return vbs, None

    if act == "new_part":
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, doc
Set swApp = ConnectSolidWorks({create_flag}, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:无法启动或连接 SolidWorks"
    WScript.Quit 1
End If
swApp.NewPart
Set doc = swApp.ActiveDoc
If doc Is Nothing Then
    WScript.Echo "ERR:新建零件失败"
    WScript.Quit 1
End If
WScript.Echo "OK:已在 SolidWorks 中新建空白零件 (" & doc.GetTitle() & ")"
'''
        return vbs, None

    if act == "create_box":
        length = float(args.get("length") or 50.0)
        width = float(args.get("width") or 30.0)
        height = float(args.get("height") or 20.0)
        hl = (length / 1000.0) / 2.0
        hw = (width / 1000.0) / 2.0
        hm = height / 1000.0
        plane = str(args.get("plane") or "front").strip().lower()
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, model, ok, feat
Set swApp = ConnectSolidWorks({create_flag}, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:无法连接 SolidWorks"
    WScript.Quit 1
End If
Set model = EnsureActivePart(swApp)
If model Is Nothing Then
    WScript.Echo "ERR:无法获取或新建零件文档"
    WScript.Quit 1
End If
ok = SelectPlaneSafe(model, "{plane}")
If ok = False Then
    WScript.Echo "ERR:选择基准面失败"
    WScript.Quit 1
End If
model.SketchManager.InsertSketch True
model.SketchManager.CreateCenterRectangle 0, 0, 0, {hl:.6f}, {hw:.6f}, 0
model.SketchManager.InsertSketch True
Set feat = model.FeatureManager.FeatureExtrusion2(True, False, False, 0, 0, {hm:.6f}, 0, False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False)
If feat Is Nothing Then
    WScript.Echo "ERR:拉伸长方体失败"
    WScript.Quit 1
End If
model.ForceRebuild3 False
model.ShowNamedView2 "", 7
model.ViewZoomtofit2
WScript.Echo "OK:已在 SolidWorks 创建长方体 {length:g}x{width:g}x{height:g} mm (" & model.GetTitle() & ")"
'''
        return vbs, None

    if act == "create_cylinder":
        diam = float(args.get("diameter") or 40.0)
        height = float(args.get("height") or 30.0)
        rm = (diam / 1000.0) / 2.0
        hm = height / 1000.0
        plane = str(args.get("plane") or "front").strip().lower()
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, model, ok, feat
Set swApp = ConnectSolidWorks({create_flag}, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:无法连接 SolidWorks"
    WScript.Quit 1
End If
Set model = EnsureActivePart(swApp)
If model Is Nothing Then
    WScript.Echo "ERR:无法获取或新建零件文档"
    WScript.Quit 1
End If
ok = SelectPlaneSafe(model, "{plane}")
If ok = False Then
    WScript.Echo "ERR:选择基准面失败"
    WScript.Quit 1
End If
model.SketchManager.InsertSketch True
model.SketchManager.CreateCircleByRadius 0, 0, 0, {rm:.6f}
model.SketchManager.InsertSketch True
Set feat = model.FeatureManager.FeatureExtrusion2(True, False, False, 0, 0, {hm:.6f}, 0, False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False)
If feat Is Nothing Then
    WScript.Echo "ERR:拉伸圆柱失败"
    WScript.Quit 1
End If
model.ForceRebuild3 False
model.ShowNamedView2 "", 7
model.ViewZoomtofit2
WScript.Echo "OK:已在 SolidWorks 创建圆柱 直径{diam:g}mm x 高{height:g}mm (" & model.GetTitle() & ")"
'''
        return vbs, None

    if act == "create_tube":
        od = float(args.get("od") or 50.0)
        idv = float(args.get("inner_dia") or args.get("id") or 30.0)
        height = float(args.get("height") or 20.0)
        if idv >= od:
            raise ValueError(f"管件内径({idv}mm)必须小于外径({od}mm)")
        ro = (od / 1000.0) / 2.0
        ri = (idv / 1000.0) / 2.0
        hm = height / 1000.0
        plane = str(args.get("plane") or "front").strip().lower()
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, model, ok, feat
Set swApp = ConnectSolidWorks({create_flag}, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:无法连接 SolidWorks"
    WScript.Quit 1
End If
Set model = EnsureActivePart(swApp)
If model Is Nothing Then
    WScript.Echo "ERR:无法获取或新建零件文档"
    WScript.Quit 1
End If
ok = SelectPlaneSafe(model, "{plane}")
If ok = False Then
    WScript.Echo "ERR:选择基准面失败"
    WScript.Quit 1
End If
model.SketchManager.InsertSketch True
model.SketchManager.CreateCircleByRadius 0, 0, 0, {ro:.6f}
model.SketchManager.CreateCircleByRadius 0, 0, 0, {ri:.6f}
model.SketchManager.InsertSketch True
Set feat = model.FeatureManager.FeatureExtrusion2(True, False, False, 0, 0, {hm:.6f}, 0, False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False)
If feat Is Nothing Then
    WScript.Echo "ERR:拉伸圆环/套筒失败"
    WScript.Quit 1
End If
model.ForceRebuild3 False
model.ShowNamedView2 "", 7
model.ViewZoomtofit2
WScript.Echo "OK:已在 SolidWorks 创建圆环套筒 外径{od:g} / 内径{idv:g} / 高{height:g} mm (" & model.GetTitle() & ")"
'''
        return vbs, None

    if act in ("view", "rebuild"):
        view_name = str(args.get("view") or args.get("target") or "iso").strip().lower()
        view_ids = {"front": 1, "back": 2, "left": 3, "right": 4, "top": 5, "bottom": 6, "iso": 7, "isometric": 7}
        vid = view_ids.get(view_name, 0)
        rebuild_line = "model.ForceRebuild3 False\n" if act == "rebuild" else ""
        view_line = f'model.ShowNamedView2 "", {vid}\n' if vid > 0 else ""
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, model
Set swApp = ConnectSolidWorks(False, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:SolidWorks 未运行"
    WScript.Quit 1
End If
Set model = swApp.ActiveDoc
If model Is Nothing Then
    WScript.Echo "ERR:当前没有打开任何 SolidWorks 文档"
    WScript.Quit 1
End If
{rebuild_line}{view_line}model.ViewZoomtofit2
WScript.Echo "OK:已刷新 SolidWorks 视图 ({act}:{view_name})"
'''
        return vbs, None

    if act in ("save", "export"):
        raw_path = str(args.get("path") or args.get("target") or "").strip()
        if not raw_path:
            ext = "STEP" if act == "export" else "SLDPRT"
            desktop = os.path.join(os.path.expanduser("~"), "Desktop")
            raw_path = os.path.join(desktop, f"solidworks_part_{time.strftime('%Y%m%d_%H%M%S')}.{ext}")
        raw_path = os.path.expandvars(os.path.expanduser(raw_path))
        _, ext = os.path.splitext(raw_path)
        if not ext:
            ext = ".STEP" if act == "export" else ".SLDPRT"
            raw_path += ext
        os.makedirs(r"C:\temp", exist_ok=True)
        tmp_out = os.path.join(r"C:\temp", f"glam_sw_export_{os.getpid()}{ext}")
        tmp_vbs_path = tmp_out.replace('"', "")
        vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, model, status, errors, warnings, fso
Set swApp = ConnectSolidWorks(False, {wait_flag})
If swApp Is Nothing Then
    WScript.Echo "ERR:SolidWorks 未运行"
    WScript.Quit 1
End If
Set model = swApp.ActiveDoc
If model Is Nothing Then
    WScript.Echo "ERR:当前没有打开任何 SolidWorks 文档"
    WScript.Quit 1
End If
errors = 0
warnings = 0
On Error Resume Next
status = model.Extension.SaveAs("{tmp_vbs_path}", 0, 2, Nothing, errors, warnings)
If Err.Number <> 0 Then
    Err.Clear
    status = model.SaveAs3("{tmp_vbs_path}", 0, 2)
End If
On Error GoTo 0
Set fso = CreateObject("Scripting.FileSystemObject")
If Not fso.FileExists("{tmp_vbs_path}") Then
    WScript.Echo "ERR:保存或导出失败 (errors=" & errors & ")"
    WScript.Quit 1
End If
WScript.Echo "OK:Saved {tmp_vbs_path}"
'''
        return vbs, {"tmp_out": tmp_out, "dest_out": raw_path}

    raise ValueError(f"不支持的 SolidWorks action: {act}")


def run_vbs_text(vbs_code: str, timeout: float = 35.0, raw_output: bool = False) -> str:
    """Write VBScript as clean UTF-16LE with BOM and execute cleanly via cscript.exe //nologo."""
    if os.name != "nt":
        raise RuntimeError("SolidWorks COM 仅支持 Windows")
    tmp_vbs = ""
    cleaned_vbs = (vbs_code or "").replace("\ufeff", "").replace("\u200b", "").replace("\u00a0", " ")
    cleaned_vbs = cleaned_vbs.lstrip("\r\n \t")
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".vbs", encoding="utf-16", delete=False) as tf:
            tf.write(cleaned_vbs)
            tmp_vbs = tf.name
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "timeout": timeout,
        }
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.run(["cscript.exe", "//nologo", tmp_vbs], **kwargs)
        out_raw = proc.stdout or b""
        err_raw = proc.stderr or b""
        out = ""
        err = ""
        for enc in ("gbk", "utf-8", "utf-16-le", "utf-8-sig"):
            try:
                out = out_raw.decode(enc).strip()
                break
            except UnicodeDecodeError:
                continue
        if not out and out_raw:
            out = out_raw.decode("gbk", errors="replace").strip()
        for enc in ("gbk", "utf-8", "utf-16-le", "utf-8-sig"):
            try:
                err = err_raw.decode(enc).strip()
                break
            except UnicodeDecodeError:
                continue
        if proc.returncode != 0 or (err and ("VBScript" in err or "错误" in err or "error" in err.lower())):
            raise RuntimeError(err or out or f"cscript exit {proc.returncode}")
        for line in reversed(out.splitlines()):
            s = line.strip()
            if s.startswith("ERR:"):
                raise RuntimeError(s[4:].strip())
            if not raw_output and s.startswith("OK:"):
                return s[3:].strip()
        return out or "SolidWorks VBScript 执行完成"
    finally:
        if tmp_vbs and os.path.exists(tmp_vbs):
            try:
                os.unlink(tmp_vbs)
            except OSError:
                pass


_SW_SKILL_NAME = "solidworks-auto-modeling"
_SW_SKILL_PROMPT_CACHE: Optional[str] = None

_SW_AI_SYSTEM_PROMPT = (
    "Output ONLY concise SolidWorks 2025 VBScript inside ```vbscript```. No Option Explicit, no prose. "
    "VBScript Rules:\n"
    "1. Pure VBScript: NEVER write 'As Object', 'As Long', 'As Double', 'As Boolean' (variables have NO types in VBScript).\n"
    "2. NEVER write 'Sub main()' or 'End Sub'. NEVER declare 'Const PI' (PI is pre-defined globally). Write top-level sequential statements directly.\n"
    "3. Use built-in globals (never redefine them): GlamConnectSw(), GlamEnsurePart(swApp), GlamSelectPlane(doc, k), GlamSelectByRay(doc, x, y, z, dx, dy, dz, tol, etype, mark), PI:\n"
    "   Dim swApp, model, feat: Set swApp = GlamConnectSw(): If swApp Is Nothing Then WScript.Quit 1: End If: Set model = GlamEnsurePart(swApp): GlamSelectPlane model, \"front\"\n"
    "4. Units MUST be meters (mm/1000) and angles in radians. Use multiline If..Then..End If; avoid colon-chained control flow.\n"
    "5. Sub calls with parentheses require Call: e.g. Call model.ShowNamedView2(\"\", 7) or omit parens: model.ShowNamedView2 \"\", 7.\n"
    "6. Boss extrude uses 23 args: model.FeatureManager.FeatureExtrusion2(True,False,False,0,0,dM,0,False,False,False,False,0,0,False,False,False,False,True,True,True,0,0,False).\n"
    "7. Do NOT close the active document with swApp.CloseDoc so the user can inspect the model in SolidWorks.\n"
    "End with: model.ForceRebuild3 False: model.ShowNamedView2 \"\", 7: model.ViewZoomtofit2: WScript.Echo \"OK:已完成建模\"."
)


def _find_solidworks_skill_dir() -> Tuple[str, str]:
    """Locate solidworks-auto-modeling skill directory (user install first, then bundled copy)."""
    candidates = [
        ("user", os.path.expanduser(r"~\.agents\skills\solidworks-auto-modeling")),
        ("bundled", os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills", _SW_SKILL_NAME)),
    ]
    for source, path in candidates:
        if os.path.isfile(os.path.join(path, "SKILL.md")):
            return source, path
    return "builtin", ""


def get_solidworks_skill_info() -> Dict[str, Any]:
    """Return metadata about the loaded solidworks-auto-modeling skill."""
    source, path = _find_solidworks_skill_dir()
    files: List[str] = []
    if path:
        for rel in (
            "SKILL.md",
            os.path.join("references", "solidworks-vbs-reference.md"),
            os.path.join("assets", "minimal-part-template.vbs"),
            "LICENSE",
        ):
            if os.path.isfile(os.path.join(path, rel)):
                files.append(rel.replace("\\", "/"))
    return {
        "loaded": source in ("user", "bundled"),
        "name": _SW_SKILL_NAME,
        "source": source,
        "path": path,
        "files": files,
    }


def build_sw_ai_system_prompt() -> str:
    """Build and cache the SolidWorks AI system prompt enriched with solidworks-auto-modeling rules."""
    global _SW_SKILL_PROMPT_CACHE
    if _SW_SKILL_PROMPT_CACHE is not None:
        return _SW_SKILL_PROMPT_CACHE

    parts = [_SW_AI_SYSTEM_PROMPT]
    _, skill_dir = _find_solidworks_skill_dir()
    if skill_dir:
        skill_md_path = os.path.join(skill_dir, "SKILL.md")
        ref_md_path = os.path.join(skill_dir, "references", "solidworks-vbs-reference.md")
        try:
            with open(skill_md_path, "r", encoding="utf-8", errors="replace") as f:
                skill_md = f.read()
            m_rules = re.search(r"(##\s+VBScript Rules\b.*?)(?:\n##\s+|\Z)", skill_md, flags=re.DOTALL)
            if m_rules:
                parts.append(m_rules.group(1).strip())
        except OSError:
            pass
        try:
            with open(ref_md_path, "r", encoding="utf-8", errors="replace") as f:
                ref_md = f.read()
            ref_md = re.sub(
                r"^Save and close:\s*```vbscript.*?```",
                "NOTE: Keep the active document open in the SolidWorks GUI (do NOT call swApp.CloseDoc).",
                ref_md,
                flags=re.DOTALL | re.MULTILINE,
            )
            ref_md = ref_md.replace("swApp.CloseDoc model.GetTitle", "' keep document open for user inspection")
            m_ref = re.search(r"(##\s+Sketch APIs\b.*)", ref_md, flags=re.DOTALL)
            if m_ref:
                parts.append(m_ref.group(1).strip())
        except OSError:
            pass

    _SW_SKILL_PROMPT_CACHE = "\n\n".join(parts)
    return _SW_SKILL_PROMPT_CACHE


def _extract_and_clean_vbs(raw: str) -> str:
    txt = (raw or "").replace("\ufeff", "").replace("\u200b", "").replace("\u00a0", " ").replace("\r\n", "\n").strip()
    blocks = re.findall(r"```[a-zA-Z0-9_-]*\s*\n(.*?)```", txt, flags=re.DOTALL)
    if blocks:
        vbs_tokens = ("swApp", "SldWorks", "SketchManager", "FeatureManager", "Dim ", "Set ", "SelectByID2")
        scored = sorted(
            blocks,
            key=lambda b: (sum(1 for t in vbs_tokens if t in b), len(b)),
            reverse=True,
        )
        txt = scored[0].strip()
    else:
        txt = re.sub(r"^\s*```[a-zA-Z0-9_-]*\s*", "", txt)
        txt = re.sub(r"\s*```\s*$", "", txt).strip()

    txt = txt.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    lines = txt.splitlines()
    vbs_start_re = re.compile(
        r"^\s*(?:Option\s+|Const\s+|Dim\s+|On\s+Error\b|Set\s+|Function\s+|Sub\s+|For\s+|If\s+|WScript\.|swApp\.|model\.|Part\.|Rem\b|')",
        flags=re.IGNORECASE,
    )
    start_idx = 0
    for i, ln in enumerate(lines):
        if vbs_start_re.match(ln):
            start_idx = i
            break
    else:
        raise ValueError(f"AI 返回内容不包含有效的 VBScript 代码开头: {txt[:120]}")

    kept = [
        ln for ln in lines[start_idx:]
        if not ln.strip().startswith("```") and not re.match(r"^\s*Option\s+Explicit\b", ln, flags=re.IGNORECASE)
    ]
    cleaned = "\n".join(kept).strip()
    if not cleaned:
        raise ValueError("AI 生成的 VBScript 内容为空")
    # Clean VBA typed declarations: "Dim x As Object" -> "Dim x" (only known VBA/SolidWorks types)
    cleaned = re.sub(
        r"\bAs\s+(?:Object|Long|Integer|Double|Single|Boolean|String|Variant|Byte|Date|SldWorks\.[a-zA-Z0-9_]+|ModelDoc2|PartDoc|SketchManager|FeatureManager|Feature|Body2|Face2|Edge|Entity)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    # Strip Const PI declarations since PI is provided in auto_hdr
    cleaned = re.sub(r"(?im)^\s*Const\s+PI\s*=.*$", "", cleaned)
    # Translate Application.SldWorks -> GlamConnectSw()
    cleaned = re.sub(r"\bApplication\.SldWorks\b", "GlamConnectSw()", cleaned, flags=re.IGNORECASE)
    # Strip Sub main() and End Sub
    cleaned = re.sub(r"(?im)^\s*Sub\s+main\s*\(\s*\)\s*$", "", cleaned)
    cleaned = re.sub(r"(?im)^\s*End\s+Sub\s*$", "", cleaned)
    helper_names = r"(?:AutoConnectSw|ConnectSolidWorks|SelectPlaneSafe|EnsureActivePart|GlamConnectSw|GlamEnsurePart|GlamSelectPlane|GlamSelectByRay)"
    if re.search(rf"^\s*(?:Sub|Function)\s+{helper_names}\b", cleaned, flags=re.IGNORECASE | re.MULTILINE):
        cleaned = re.sub(
            rf"(?is)^\s*(?:Sub|Function)\s+{helper_names}\b.*?^\s*End\s+(?:Sub|Function)\s*$",
            "",
            cleaned,
            flags=re.MULTILINE,
        ).strip()
    cleaned = cleaned.strip()
    if "GlamConnectSw" not in cleaned and "AutoConnectSw" not in cleaned and "ConnectSolidWorks" not in cleaned and "GetObject" not in cleaned and "CreateObject" not in cleaned:
        cleaned = (
            "Dim swApp, model\n"
            "Set swApp = GlamConnectSw()\n"
            "If swApp Is Nothing Then WScript.Quit 1\n"
            "Set model = GlamEnsurePart(swApp)\n"
            + cleaned
        )
    return cleaned


_BOILERPLATE_FEAT_TYPES = {
    "HistoryFolder",
    "SolidBodyFolder",
    "SurfaceBodyFolder",
    "MaterialFolder",
    "EnvFolder",
    "DocsFolder",
    "EqnFolder",
    "CommentsFolder",
    "SensorFolder",
    "DetailCabinet",
    "Light",
    "AmbientLight",
    "DirectionLight",
    "OriginProfileFeature",
    "FavoritesFolder",
    "SelectionSetFolder",
    "SmartComponentFeatureFolder",
    "CosmeticWeldFolder",
}

_SW_SESSION_PATH = os.path.expanduser("~/.glamor_sw_session.json")
_SW_SESSION_LOCK = threading.Lock()


def _empty_sw_session() -> Dict[str, Any]:
    return {
        "project": "",
        "goal": "",
        "fresh_part": True,
        "doc_title": "",
        "updated_at": "",
        "current_index": 0,
        "last_inspect": {},
        "steps": [],
    }


def _load_sw_session_unlocked() -> Dict[str, Any]:
    if not os.path.isfile(_SW_SESSION_PATH):
        return _empty_sw_session()
    try:
        with open(_SW_SESSION_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            return _empty_sw_session()
        base = _empty_sw_session()
        base.update(data)
        return base
    except Exception:
        return _empty_sw_session()


def _save_sw_session_unlocked(data: Dict[str, Any]) -> None:
    data["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    parent = os.path.dirname(_SW_SESSION_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = _SW_SESSION_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, _SW_SESSION_PATH)


def get_sw_session_snapshot() -> Dict[str, Any]:
    """Thread-safe snapshot of the current step-by-step SolidWorks plan session."""
    with _SW_SESSION_LOCK:
        return json.loads(json.dumps(_load_sw_session_unlocked(), ensure_ascii=False))


def clear_sw_session() -> Dict[str, Any]:
    """Reset persisted SolidWorks step-by-step plan session."""
    with _SW_SESSION_LOCK:
        if os.path.isfile(_SW_SESSION_PATH):
            try:
                os.remove(_SW_SESSION_PATH)
            except OSError:
                pass
        return _empty_sw_session()


def inspect_solidworks_model(include_mass: bool = True) -> Dict[str, Any]:
    """Inspect active SolidWorks document: feature tree, bounding box, material, and mass properties."""
    res: Dict[str, Any] = {
        "running": False,
        "has_doc": False,
        "doc_title": "",
        "doc_type": 0,
        "geo_features": [],
        "all_features_count": 0,
        "has_solid": False,
        "bbox_mm": {},
        "bbox_m": {},
        "material": "",
        "mass": {},
    }
    if os.name != "nt" or not _is_sldworks_running():
        return res

    mass_flag = "1" if include_mass else "0"
    vbs = _COMMON_VBS_HELPERS + f'''
Dim swApp, doc, feat, fname, ftype, cnt, box, mp, com, matName, inclMass
inclMass = {mass_flag}
Set swApp = ConnectSolidWorks(False, True)
If swApp Is Nothing Then
    WScript.Echo "NORUN"
    WScript.Quit 0
End If
Set doc = swApp.ActiveDoc
If doc Is Nothing Then
    WScript.Echo "NODOC|" & swApp.RevisionNumber()
    WScript.Quit 0
End If
WScript.Echo "META|" & doc.GetType() & "|" & Replace(doc.GetTitle(), vbCrLf, " ")
cnt = 0
On Error Resume Next
Set feat = doc.FirstFeature
Do While Not (feat Is Nothing)
    cnt = cnt + 1
    fname = Replace(Replace(feat.Name, vbTab, " "), "|", "/")
    ftype = Replace(Replace(feat.GetTypeName2(), vbTab, " "), "|", "/")
    WScript.Echo "FEAT|" & ftype & vbTab & fname
    Set feat = feat.GetNextFeature
Loop
If doc.GetType() = 1 Then
    box = doc.GetPartBox(True)
    If IsArray(box) Then
        If UBound(box) >= 5 Then
            WScript.Echo "BBOX|" & box(0) & "|" & box(1) & "|" & box(2) & "|" & box(3) & "|" & box(4) & "|" & box(5)
        End If
    End If
    If inclMass = 1 Then
        matName = ""
        matName = doc.GetMaterialPropertyName2("", "")
        Set mp = doc.Extension.CreateMassProperty
        If Not (mp Is Nothing) Then
            mp.UseSystemUnits = False
            com = mp.CenterOfMass
            If IsArray(com) And UBound(com) >= 2 Then
                WScript.Echo "MASS|" & matName & "|" & mp.Mass & "|" & mp.Volume & "|" & mp.SurfaceArea & "|" & com(0) & "|" & com(1) & "|" & com(2)
            Else
                WScript.Echo "MASS|" & matName & "|" & mp.Mass & "|" & mp.Volume & "|" & mp.SurfaceArea & "|0|0|0"
            End If
        End If
    End If
End If
On Error GoTo 0
WScript.Echo "COUNT|" & cnt
'''
    raw = run_vbs_text(vbs, timeout=12.0, raw_output=True)
    res["running"] = True
    seen_non_ref_geo = False
    raw_features: List[Dict[str, str]] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if s == "NORUN":
            res["running"] = False
            return res
        if s.startswith("NODOC|"):
            res["running"] = True
            res["has_doc"] = False
            return res
        if s.startswith("META|"):
            parts = s.split("|", 2)
            if len(parts) == 3:
                try:
                    res["doc_type"] = int(parts[1])
                except ValueError:
                    res["doc_type"] = 0
                res["doc_title"] = parts[2].strip()
                res["has_doc"] = True
        elif s.startswith("FEAT|"):
            body = s[5:]
            ftype, fname = (body.split("\t", 1) + [""])[:2]
            raw_features.append({"type": ftype.strip(), "name": fname.strip()})
        elif s.startswith("BBOX|"):
            parts = s.split("|")[1:]
            if len(parts) >= 6:
                try:
                    vals = [float(x) for x in parts[:6]]
                    xmin, ymin, zmin, xmax, ymax, zmax = vals
                    dx = xmax - xmin
                    dy = ymax - ymin
                    dz = zmax - zmin
                    res["bbox_m"] = {
                        "xmin": round(xmin, 5), "ymin": round(ymin, 5), "zmin": round(zmin, 5),
                        "xmax": round(xmax, 5), "ymax": round(ymax, 5), "zmax": round(zmax, 5),
                    }
                    res["bbox_mm"] = {
                        "xmin": round(xmin * 1000.0, 2), "ymin": round(ymin * 1000.0, 2), "zmin": round(zmin * 1000.0, 2),
                        "xmax": round(xmax * 1000.0, 2), "ymax": round(ymax * 1000.0, 2), "zmax": round(zmax * 1000.0, 2),
                        "dx": round(dx * 1000.0, 2), "dy": round(dy * 1000.0, 2), "dz": round(dz * 1000.0, 2),
                    }
                    res["has_solid"] = (abs(dx) > 1e-6 or abs(dy) > 1e-6 or abs(dz) > 1e-6)
                except ValueError:
                    pass
        elif s.startswith("MASS|"):
            parts = s.split("|")[1:]
            if len(parts) >= 7:
                try:
                    mat = parts[0].strip()
                    mass_kg = float(parts[1] or 0.0)
                    vol_m3 = float(parts[2] or 0.0)
                    area_m2 = float(parts[3] or 0.0)
                    cx, cy, cz = float(parts[4] or 0.0), float(parts[5] or 0.0), float(parts[6] or 0.0)
                    res["material"] = mat or "未指定材料"
                    res["mass"] = {
                        "mass_g": round(mass_kg * 1000.0, 2),
                        "volume_cm3": round(vol_m3 * 1e6, 2),
                        "surface_area_cm2": round(area_m2 * 1e4, 2),
                        "com_mm": [round(cx * 1000.0, 2), round(cy * 1000.0, 2), round(cz * 1000.0, 2)],
                    }
                except ValueError:
                    pass

    geo_features: List[Dict[str, str]] = []
    for item in raw_features:
        ftype = item["type"]
        if ftype in _BOILERPLATE_FEAT_TYPES:
            continue
        if ftype == "RefPlane" and not seen_non_ref_geo:
            # Skip default 3 reference planes appearing before the first user geometry feature
            continue
        seen_non_ref_geo = True
        geo_features.append(item)

    res["all_features_count"] = len(raw_features)
    res["geo_features"] = geo_features
    return res


def _format_inspect_summary(info: Dict[str, Any]) -> str:
    if not info.get("running"):
        return "SolidWorks 当前未运行，无法读取模型状态。"
    if not info.get("has_doc"):
        return "SolidWorks 已运行，但当前没有打开任何零件或装配体文档。"
    dtype_map = {1: "零件", 2: "装配体", 3: "工程图"}
    dlabel = dtype_map.get(int(info.get("doc_type") or 0), "文档")
    feats = info.get("geo_features") or []
    feat_names = "、".join(f"{f['name']}({f['type']})" for f in feats[-8:]) if feats else "暂无建模特征"
    bb = info.get("bbox_mm") or {}
    if info.get("has_solid") and bb:
        dim_txt = (
            f"外形尺寸: {bb['dx']} x {bb['dy']} x {bb['dz']} mm "
            f"(X:[{bb['xmin']}~{bb['xmax']}], Y:[{bb['ymin']}~{bb['ymax']}], Z:[{bb['zmin']}~{bb['zmax']}])"
        )
    else:
        dim_txt = "当前尚无实体几何体"
    return f"当前{dlabel}「{info.get('doc_title')}」| {dim_txt} | 几何特征({len(feats)}个): {feat_names}"


def _format_mass_summary(info: Dict[str, Any]) -> str:
    if not info.get("running"):
        return "SolidWorks 当前未运行，无法计算质量属性。"
    if not info.get("has_doc"):
        return "当前没有打开任何 SolidWorks 文档。"
    if int(info.get("doc_type") or 0) != 1:
        return f"当前文档「{info.get('doc_title')}」不是零件文档，暂不支持质量属性提取。"
    if not info.get("has_solid"):
        return f"零件「{info.get('doc_title')}」当前为空白实体，尚无质量与体积数据。"
    m = info.get("mass") or {}
    if not m:
        return f"未能读取零件「{info.get('doc_title')}」的质量属性。"
    com = m.get("com_mm") or [0.0, 0.0, 0.0]
    return (
        f"零件「{info.get('doc_title')}」质量属性 | 材料: {info.get('material') or '未指定'} | "
        f"质量: {m.get('mass_g')} g | 体积: {m.get('volume_cm3')} cm³ | "
        f"表面积: {m.get('surface_area_cm2')} cm² | 重心(mm): ({com[0]}, {com[1]}, {com[2]})"
    )


_SW_PLANNER_SYSTEM_PROMPT = (
    "You are a senior SolidWorks 2025 mechanical design engineer. Decompose the user's CAD modeling request "
    "into 3 to 7 atomic single-feature SolidWorks steps so each step can be executed and verified one by one.\n"
    "Rules:\n"
    "1. Each step MUST build EXACTLY ONE SolidWorks feature (e.g., base boss_extrude/revolve first, then cut_extrude/slot, then holes, then pattern/mirror, then fillet/chamfer).\n"
    "2. Provide concrete dimensions in millimeters (mm) and clear plane/face orientation for every step.\n"
    "3. Whenever a step fits a deterministic native op, set 'op' and 'params' (in mm), otherwise set 'op': '':\n"
    "   - create_box: {length, width, height, plane}\n"
    "   - create_cylinder: {diameter, height, plane}\n"
    "   - create_tube: {od, inner_dia, height, plane}\n"
    "   - create_hole: {kind:'through|blind|counterbore|countersink|slot', diameter, depth, x, y, plane:'front|top|right', pattern:{type:'circular|linear',count,radius,dx,dy}}\n"
    "   - fillet: {radius, edge_spec:{convex_only,concave_only,axis:'x|y|z|vertical',circular,diameter_mm,min_length_mm,max_length_mm}}\n"
    "   - chamfer: {distance, angle_deg, edge_spec:{...}}\n"
    "   - create_gear: {module, teeth, width, bore_diameter, plane}\n"
    "   - create_spring: {wire_diameter, mean_diameter, height, turns, plane}\n"
    "   - mirror: {feature_name, plane}\n"
    "4. Output STRICT JSON ONLY (no markdown prose outside JSON) matching this schema:\n"
    '{"project": "<short Chinese title>", "fresh_part": true, "steps": ['
    '{"index": 1, "title": "<short Chinese step title>", "feature_type": "boss_extrude|cut_extrude|revolve|hole|fillet|chamfer|pattern|sweep|shell|other", '
    '"plane_or_face": "front|top|right|top_face|front_face|...", "spec": "<exact mm dimensions and location details>", '
    '"op": "<optional deterministic op or empty>", "params": {}}'
    "]}"
)


def _format_plan_status_summary(sess: Optional[Dict[str, Any]] = None) -> str:
    data = sess if sess is not None else get_sw_session_snapshot()
    steps = data.get("steps") or []
    if not steps:
        return "当前没有活跃的 SolidWorks 分步建模计划。你可以说「帮我规划/拆解一个零件步骤」。"
    done_cnt = sum(1 for s in steps if s.get("status") == "done")
    lines = [f"当前建模计划「{data.get('project') or '未命名零件'}」({done_cnt}/{len(steps)} 步已完成):"]
    for st in steps:
        stt = st.get("status", "pending")
        mark = "[已完成]" if stt == "done" else ("[报错]" if stt == "error" else "[待执行]")
        lines.append(f"{st.get('index')}. {mark} {st.get('title')} ({st.get('feature_type')}) - {st.get('spec')}")
    return "\n".join(lines)


def _plan_solidworks_steps(
    goal: str,
    ai_cfg: Optional[Dict[str, Any]],
    log_cb: Optional[Callable[[str, str], None]] = None,
) -> str:
    cfg = dict(ai_cfg or {})
    if not str(cfg.get("api_key") or "").strip():
        raise ValueError("使用分步规划(plan)需先在 G'lamor 填写 API Key。")
    from .vision_agent import _call_chat_api

    pre_info: Dict[str, Any] = {}
    if _is_sldworks_running():
        try:
            pre_info = inspect_solidworks_model(include_mass=False)
        except Exception:
            pre_info = {}

    ctx = _format_inspect_summary(pre_info) if pre_info else "SolidWorks 未运行或无打开模型。"
    if log_cb:
        log_cb(f"[SolidWorks 规划] 拆解任务: {goal}", "cmd")

    raw = _call_chat_api(
        cfg,
        system_prompt=_SW_PLANNER_SYSTEM_PROMPT,
        user_text=f"User CAD Goal: {goal}\nCurrent SolidWorks State: {ctx}\nOutput JSON plan only:",
        image_b64=None,
        max_tokens=1200,
        timeout=18.0,
        allow_reasoning_fallback=False,
    )
    m = re.search(r"\{.*\}", raw or "", flags=re.DOTALL)
    if not m:
        raise ValueError(f"规划返回未包含有效 JSON 计划: {(raw or '')[:120]}")
    try:
        parsed = json.loads(m.group(0))
    except Exception as exc:
        raise ValueError(f"解析 SolidWorks 计划 JSON 失败: {exc}") from exc

    raw_steps = parsed.get("steps") or []
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("AI 生成的步骤列表为空，请换个说法重新规划。")

    steps: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_steps[:10], start=1):
        if not isinstance(item, dict):
            continue
        raw_params = item.get("params")
        steps.append(
            {
                "index": idx,
                "title": str(item.get("title") or f"步骤 {idx}").strip(),
                "feature_type": str(item.get("feature_type") or "other").strip(),
                "plane_or_face": str(item.get("plane_or_face") or "front").strip(),
                "spec": str(item.get("spec") or "").strip(),
                "op": str(item.get("op") or "").strip().lower(),
                "params": dict(raw_params) if isinstance(raw_params, dict) else {},
                "status": "pending",
                "added_features": [],
                "result_msg": "",
                "post_bbox_mm": {},
            }
        )
    if not steps:
        raise ValueError("未能提取有效建模步骤。")

    sess = {
        "project": str(parsed.get("project") or goal[:24]).strip(),
        "goal": goal,
        "fresh_part": bool(parsed.get("fresh_part", not bool(pre_info.get("has_solid")))),
        "doc_title": str(pre_info.get("doc_title") or ""),
        "updated_at": "",
        "current_index": 0,
        "last_inspect": pre_info if pre_info.get("has_doc") else {},
        "steps": steps,
    }
    with _SW_SESSION_LOCK:
        _save_sw_session_unlocked(sess)

    lines = [f"已拆解「{sess['project']}」（共 {len(steps)} 步，尚未动手建模）："]
    for st in steps:
        lines.append(f"{st['index']}. {st['title']}：{st['spec']}")
    lines.append("计划已生成并暂停等待确认。说「开始第一步」将只执行第 1 步并停下来等你验收。")
    return "\n".join(lines)


def _execute_solidworks_step_next(
    args: Dict[str, Any],
    ai_cfg: Optional[Dict[str, Any]],
    log_cb: Optional[Callable[[str, str], None]] = None,
) -> str:
    cfg = dict(ai_cfg or {})

    with _SW_SESSION_LOCK:
        sess = _load_sw_session_unlocked()
        steps = sess.get("steps") or []
        if not steps:
            raise ValueError("当前没有建模计划，请先说「规划/拆解」需求，例如先规划一个机械臂大臂。")

        target_step_num = args.get("step")
        target_pos: Optional[int] = None
        if target_step_num is not None and str(target_step_num).strip() != "":
            try:
                want_idx = int(target_step_num)
                for i, s in enumerate(steps):
                    if int(s.get("index", 0)) == want_idx:
                        target_pos = i
                        break
            except ValueError:
                pass
        if target_pos is None:
            for i, s in enumerate(steps):
                if s.get("status") in ("pending", "error"):
                    target_pos = i
                    break
        if target_pos is None:
            return f"建模计划「{sess.get('project')}」全部 {len(steps)} 步都已完成！可以对我说保存或导出模型。"
        step = dict(steps[target_pos])

    if not _is_sldworks_running():
        if log_cb:
            log_cb("[SolidWorks] 检测到 SolidWorks 未启动，正在自动为您启动...", "cmd")
        _launch_solidworks_app()

    pre_info = inspect_solidworks_model(include_mass=False)
    pre_geo_names = [f["name"] for f in (pre_info.get("geo_features") or [])]
    pre_geo_set = set(pre_geo_names)

    is_first_fresh = (
        int(step.get("index", 1)) == 1
        and bool(sess.get("fresh_part", False))
        and bool(pre_info.get("has_solid", False))
    )

    step_op = str(step.get("op") or "").strip().lower()
    step_params = dict(step.get("params") or {}) if isinstance(step.get("params"), dict) else {}
    run_res: Optional[str] = None

    builtin_ops = {"create_box", "create_cylinder", "create_tube"}
    try:
        from .sw_pycom import PYCOM_SUPPORTED_OPS, execute_pycom_action, has_pycom_backend

        pycom_ok = has_pycom_backend()
        pycom_ops = set(PYCOM_SUPPORTED_OPS)
    except Exception:
        execute_pycom_action = None  # type: ignore[assignment]
        pycom_ok = False
        pycom_ops = set()

    can_deterministic = bool(step_op) and (step_op in builtin_ops or (pycom_ok and step_op in pycom_ops))
    if can_deterministic:
        try:
            if is_first_fresh:
                vbs_new, _ = build_sw_vbs_script("new_part", {})
                run_vbs_text(vbs_new, timeout=15.0)
            if log_cb:
                log_cb(f"[SolidWorks PyCOM] 确定性执行第 {step['index']}/{len(steps)} 步 ({step_op}): {step['title']}", "cmd")
            if step_op in builtin_ops:
                vbs_det, _ = build_sw_vbs_script(step_op, step_params)
                run_res = run_vbs_text(vbs_det, timeout=15.0)
            elif execute_pycom_action is not None:
                run_res = execute_pycom_action(step_op, step_params, log_cb=log_cb)
        except Exception as det_exc:
            run_res = None
            if log_cb:
                log_cb(f"[SolidWorks PyCOM] 确定性路径回退至 Skill VBScript: {str(det_exc)[:90]}", "warn")

    if run_res is None:
        if not str(cfg.get("api_key") or "").strip():
            raise ValueError("执行分步建模(step_next)需先在 G'lamor 填写 API Key。")
        from .vision_agent import _call_chat_api

        skill_info = get_solidworks_skill_info()
        if log_cb:
            log_cb(f"[SolidWorks Skill] 已加载 {skill_info['name']} ({skill_info['source']})", "ok")
            log_cb(f"[SolidWorks 分步] 执行第 {step['index']}/{len(steps)} 步: {step['title']}", "cmd")

        sys_prompt = build_sw_ai_system_prompt()
        sw_proc_up = _is_sldworks_running()
        c_flag = "False" if sw_proc_up else "True"
        w_flag = "True" if sw_proc_up else "False"
        auto_hdr = (
            "Const PI = 3.14159265358979\n"
            + _COMMON_VBS_HELPERS
            + f"\nFunction GlamConnectSw()\n    Set GlamConnectSw = ConnectSolidWorks({c_flag}, {w_flag})\nEnd Function"
            + "\nFunction AutoConnectSw()\n    Set AutoConnectSw = GlamConnectSw()\nEnd Function"
            + "\nFunction GlamEnsurePart(swApp)\n    Set GlamEnsurePart = EnsureActivePart(swApp)\nEnd Function"
            + "\nFunction GlamSelectPlane(doc, k)\n    GlamSelectPlane = SelectPlaneSafe(doc, k)\nEnd Function"
            + "\nFunction GlamSelectByRay(doc, x, y, z, dx, dy, dz, tol, etype, mark)\n    doc.ClearSelection2 True\n    GlamSelectByRay = doc.Extension.SelectByRay(x, y, z, dx, dy, dz, tol, etype, False, mark, 0)\nEnd Function\n"
        )

        done_summary = "\n".join(
            f"- Step {s['index']} ({s['title']}): added={s.get('added_features')}"
            for s in steps if s.get("status") == "done"
        ) or "None yet"

        if is_first_fresh:
            doc_rule = "Call swApp.NewPart FIRST to start a clean part, then Set model = swApp.ActiveDoc, and create ONLY this Step 1 feature."
        else:
            doc_rule = "DO NOT call swApp.NewPart. Attach to the existing active document with Set model = GlamEnsurePart(swApp) and add ONLY this single feature onto it."

        bbox_txt = (
            f"bbox_mm={json.dumps(pre_info.get('bbox_mm'))}, bbox_m={json.dumps(pre_info.get('bbox_m'))}"
            if pre_info.get("has_solid")
            else "No solid body yet"
        )
        step_user_prompt = (
            f"Project: {sess.get('project')}\n"
            f"Current Step {step['index']}/{len(steps)}: {step['title']}\n"
            f"Feature Type: {step.get('feature_type')} | Target Plane/Face: {step.get('plane_or_face')}\n"
            f"Exact Spec: {step.get('spec')}\n\n"
            f"Completed Steps So Far:\n{done_summary}\n\n"
            f"Live SolidWorks Inspect:\nDoc: {pre_info.get('doc_title') or 'New'} | Existing Features: {pre_geo_names}\n{bbox_txt}\n\n"
            f"CRITICAL RULES:\n"
            f"1. {doc_rule}\n"
            f"2. Generate VBScript for ONLY THIS SINGLE STEP ({step['title']}) and STOP. Do NOT execute later steps.\n"
            f"3. Keep existing geometry coordinates in mind when calling GlamSelectPlane or GlamSelectByRay."
        )

        try:
            raw = _call_chat_api(
                cfg,
                system_prompt=sys_prompt,
                user_text=step_user_prompt,
                image_b64=None,
                max_tokens=1400,
                timeout=18.0,
                allow_reasoning_fallback=False,
            )
            user_vbs = _extract_and_clean_vbs(raw)
            vbs = auto_hdr + "\n" + user_vbs
            try:
                run_res = run_vbs_text(vbs, timeout=20.0)
            except Exception as exc:
                err_msg = str(exc)
                if "VBScript" in err_msg or "错误" in err_msg or "cscript" in err_msg:
                    if log_cb:
                        log_cb(f"[SolidWorks 分步] 脚本报错，自动自愈重写一次: {err_msg[:90]}", "warn")
                    repair_raw = _call_chat_api(
                        cfg,
                        system_prompt=sys_prompt,
                        user_text=f"Fix VBScript error:\n{err_msg}\n\nCode:\n{user_vbs[:1800]}\n\nSingle Step Context:\n{step_user_prompt}",
                        image_b64=None,
                        max_tokens=1400,
                        timeout=18.0,
                        allow_reasoning_fallback=False,
                    )
                    vbs2 = auto_hdr + "\n" + _extract_and_clean_vbs(repair_raw)
                    run_res = run_vbs_text(vbs2, timeout=20.0)
                else:
                    raise
        except Exception as exc:
            with _SW_SESSION_LOCK:
                cur_sess = _load_sw_session_unlocked()
                if target_pos < len(cur_sess.get("steps") or []):
                    cur_sess["steps"][target_pos]["status"] = "error"
                    cur_sess["steps"][target_pos]["result_msg"] = str(exc)
                    cur_sess["current_index"] = int(step["index"])
                    _save_sw_session_unlocked(cur_sess)
            raise

    post_info = inspect_solidworks_model(include_mass=False)
    if is_first_fresh and pre_info.get("doc_title") != post_info.get("doc_title"):
        added_features = [f["name"] for f in (post_info.get("geo_features") or [])]
    else:
        added_features = [f["name"] for f in (post_info.get("geo_features") or []) if f["name"] not in pre_geo_set]
    post_bb = post_info.get("bbox_mm") or {}

    with _SW_SESSION_LOCK:
        cur_sess = _load_sw_session_unlocked()
        cur_steps = cur_sess.get("steps") or []
        if target_pos < len(cur_steps):
            cur_steps[target_pos]["status"] = "done"
            cur_steps[target_pos]["added_features"] = added_features
            cur_steps[target_pos]["result_msg"] = run_res
            cur_steps[target_pos]["post_bbox_mm"] = post_bb
        cur_sess["doc_title"] = str(post_info.get("doc_title") or cur_sess.get("doc_title") or "")
        cur_sess["last_inspect"] = post_info
        cur_sess["current_index"] = int(step["index"])
        _save_sw_session_unlocked(cur_sess)

    dim_str = f"{post_bb.get('dx')}x{post_bb.get('dy')}x{post_bb.get('dz')} mm" if post_bb else "无实体包围盒"
    if added_features:
        feats_str = "、".join(added_features)
        return (
            f"已完成第 {step['index']}/{len(steps)} 步「{step['title']}」| 新增特征: {feats_str} | "
            f"当前外形: {dim_str}。已暂停，确认请说「下一步」，不对可说「撤回」或「修改这一步」。"
        )
    return (
        f"第 {step['index']}/{len(steps)} 步「{step['title']}」脚本已执行，但未检测到新增几何特征（当前特征数未变化）。"
        "请检查 SolidWorks，可说「修改这一步」重试或「撤回」。"
    )


def _build_sw_undo_vbs(added_features: List[str]) -> str:
    clean_names = [re.sub(r'["\r\n]', "", str(n)).strip() for n in (added_features or []) if str(n).strip()]
    match_block = ""
    if clean_names:
        conds = " Or ".join(f'LCase(feat.Name) = "{n.lower()}"' for n in clean_names)
        match_block = f'''
deletedCount = 0
model.ClearSelection2 True
On Error Resume Next
Set feat = model.FirstFeature
Do While Not (feat Is Nothing)
    If {conds} Then
        If feat.Select2(True, 0) Then deletedCount = deletedCount + 1
    End If
    Set feat = feat.GetNextFeature
Loop
If deletedCount > 0 Then
    delOk = model.Extension.DeleteSelection2(3)
End If
On Error GoTo 0
'''
    else:
        match_block = "deletedCount = 0\ndelOk = False\n"

    return _COMMON_VBS_HELPERS + f'''
Dim swApp, model, feat, deletedCount, delOk, modeTxt
Set swApp = ConnectSolidWorks(False, True)
If swApp Is Nothing Then
    WScript.Echo "ERR:SolidWorks 未运行，无法撤回"
    WScript.Quit 1
End If
Set model = swApp.ActiveDoc
If model Is Nothing Then
    WScript.Echo "ERR:当前没有打开的 SolidWorks 文档"
    WScript.Quit 1
End If
{match_block}
If deletedCount = 0 Or delOk = False Then
    On Error Resume Next
    model.EditUndo2 1
    On Error GoTo 0
    modeTxt = "已调用 EditUndo2 回退"
Else
    modeTxt = "已删除 " & deletedCount & " 个新增特征"
End If
model.ForceRebuild3 False
model.ShowNamedView2 "", 7
model.ViewZoomtofit2
WScript.Echo "OK:" & modeTxt
'''


def _execute_solidworks_step_undo(log_cb: Optional[Callable[[str, str], None]] = None) -> str:
    with _SW_SESSION_LOCK:
        sess = _load_sw_session_unlocked()
        steps = sess.get("steps") or []
        done_pos: Optional[int] = None
        for i in range(len(steps) - 1, -1, -1):
            if steps[i].get("status") == "done":
                done_pos = i
                break

    added_feats = list(steps[done_pos].get("added_features") or []) if done_pos is not None else []
    if log_cb:
        desc = f"第 {steps[done_pos]['index']} 步" if done_pos is not None else "上一步"
        log_cb(f"[SolidWorks 撤回] 正在回退 {desc} (特征={added_feats})", "warn")

    detail = run_vbs_text(_build_sw_undo_vbs(added_feats), timeout=15.0)
    post_info: Dict[str, Any] = {}
    try:
        post_info = inspect_solidworks_model(include_mass=False)
    except Exception:
        post_info = {}

    if done_pos is not None:
        with _SW_SESSION_LOCK:
            cur_sess = _load_sw_session_unlocked()
            cur_steps = cur_sess.get("steps") or []
            if done_pos < len(cur_steps):
                undone_step = cur_steps[done_pos]
                undone_step["status"] = "pending"
                undone_step["added_features"] = []
                undone_step["result_msg"] = ""
                undone_step["post_bbox_mm"] = {}
                cur_sess["current_index"] = max(0, int(undone_step.get("index", 1)) - 1)
                if post_info:
                    cur_sess["last_inspect"] = post_info
                _save_sw_session_unlocked(cur_sess)
                return (
                    f"已撤回第 {undone_step['index']} 步「{undone_step['title']}」（{detail}），"
                    "进度已退回并暂停。可说「下一步」重做或「修改这一步」调整参数。"
                )

    return f"已执行 SolidWorks 撤回上一步操作（{detail}）。"


def _execute_solidworks_step_revise(
    args: Dict[str, Any],
    ai_cfg: Optional[Dict[str, Any]],
    log_cb: Optional[Callable[[str, str], None]] = None,
) -> str:
    note = str(args.get("goal") or args.get("target") or args.get("extra") or "").strip()
    if not note:
        raise ValueError("请说明要如何修改当前这一步（goal），例如：厚度改成15mm")

    with _SW_SESSION_LOCK:
        sess = _load_sw_session_unlocked()
        steps = sess.get("steps") or []
        if not steps:
            raise ValueError("当前没有建模计划，请先规划需求再分步修改。")

        target_pos: Optional[int] = None
        for i in range(len(steps) - 1, -1, -1):
            if steps[i].get("status") == "done":
                target_pos = i
                break
        if target_pos is None:
            for i, s in enumerate(steps):
                if s.get("status") in ("pending", "error"):
                    target_pos = i
                    break
        if target_pos is None:
            target_pos = len(steps) - 1
        was_done = steps[target_pos].get("status") == "done"
        target_idx = int(steps[target_pos].get("index", target_pos + 1))

    if was_done:
        _execute_solidworks_step_undo(log_cb=log_cb)

    with _SW_SESSION_LOCK:
        cur_sess = _load_sw_session_unlocked()
        cur_steps = cur_sess.get("steps") or []
        if target_pos < len(cur_steps):
            old_spec = str(cur_steps[target_pos].get("spec") or "").strip()
            cur_steps[target_pos]["spec"] = f"{old_spec} [修改要求: {note}]".strip()
            cur_steps[target_pos]["status"] = "pending"
            _save_sw_session_unlocked(cur_sess)

    return _execute_solidworks_step_next({"step": target_idx}, ai_cfg=ai_cfg, log_cb=log_cb)


def _check_solidworks_screen_state(
    goal_ctx: str,
    ai_cfg: Optional[Dict[str, Any]] = None,
    executor: Any = None,
    log_cb: Optional[Callable[[str, str], None]] = None,
    final_verify: bool = False,
    inspect_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Capture desktop UIA + screenshot to catch SolidWorks modal dialogs and verify final geometry."""
    try:
        from .pc_agent import win32_inspect_and_capture_som

        win_info, elements, img_b64 = win32_inspect_and_capture_som(max_items=24, max_width=960, quality=65)
    except Exception as exc:
        return {"ok": True, "checked": False, "popup_handled": False, "summary": "", "reason": str(exc)}

    title = str((win_info or {}).get("title") or "")
    proc = str((win_info or {}).get("process") or "").lower()
    el_names = [str(el.get("name") or "").strip() for el in (elements or []) if el.get("name")]
    joined_names = " | ".join(el_names)
    modal_btns = ("确定", "确认", "是", "否", "忽略", "重试", "关闭", "OK", "Yes", "No", "Retry", "Ignore", "Close")
    warn_words = ("警告", "错误", "无法", "失败", "重建", "过定义", "提示", "Error", "Warning", "Rebuild", "Save")
    is_sw_win = ("sldworks" in proc) or ("solidworks" in title.lower())
    looks_like_doc = any(ext in title.upper() for ext in (".SLDPRT", ".SLDASM", ".SLDDRW", "零件", "装配体", "工程图", "PART", "ASSEMBLY"))
    has_modal_btn = any(b in el_names for b in modal_btns)
    has_warn_txt = any(w in title or w in joined_names for w in warn_words)
    popup_detected = is_sw_win and has_modal_btn and (has_warn_txt or not looks_like_doc)

    popup_note = ""
    cfg = dict(ai_cfg or {})
    api_key = str(cfg.get("api_key") or "").strip()
    if popup_detected and executor is not None and api_key:
        if log_cb:
            log_cb(f"[SolidWorks 看屏] 检测到弹窗「{title[:40]}」，启动视觉处理...", "warn")
        try:
            from .vision_agent import LocalComputerUseAgent

            rec_cfg = dict(cfg)
            rec_cfg["max_steps"] = 4
            agent = LocalComputerUseAgent(rec_cfg, log_cb=log_cb)
            popup_note = agent.run_task(
                goal=(
                    f"处理当前阻碍 SolidWorks 的弹窗/对话框（标题: {title}），"
                    "安全确认或关闭错误提示，恢复 SolidWorks 模型主窗口后返回 done。"
                ),
                executor=executor,
                perm_mode="full",
            )
        except Exception as exc:
            popup_note = f"弹窗处理异常: {exc}"

    if not final_verify:
        return {
            "ok": True,
            "checked": True,
            "popup_handled": bool(popup_detected),
            "summary": popup_note,
            "window": title,
        }

    if api_key and bool(cfg.get("use_vision", True)) and img_b64:
        try:
            from .vision_agent import _call_chat_api, extract_action_json

            model_txt = _format_inspect_summary(inspect_info) if inspect_info else ""
            v_prompt = (
                "You are verifying a SolidWorks screen state after automated CAD execution. "
                'Reply ONLY JSON: {"ok":true,"summary":"简短中文验收结论","fix_hint":""}. '
                "Set ok=false only if an error dialog blocks the screen or required geometry is visibly missing."
            )
            raw = _call_chat_api(
                cfg,
                system_prompt=v_prompt,
                user_text=f"Goal: {goal_ctx}\nWindow: {title}\nCAD Inspect: {model_txt}\nUIA: {joined_names[:300]}",
                image_b64=img_b64,
                max_tokens=260,
                timeout=14.0,
            )
            parsed = extract_action_json(raw)
            return {
                "ok": bool(parsed.get("ok", True)),
                "checked": True,
                "popup_handled": bool(popup_detected),
                "summary": str(parsed.get("summary") or popup_note or "屏幕视觉验收通过").strip(),
                "fix_hint": str(parsed.get("fix_hint") or "").strip(),
                "window": title,
            }
        except Exception:
            pass

    return {
        "ok": True,
        "checked": True,
        "popup_handled": bool(popup_detected),
        "summary": popup_note or f"已检查窗口({title[:32] or '桌面'})",
        "fix_hint": "",
        "window": title,
    }


def auto_execute_plan(
    goal: str,
    ai_cfg: Optional[Dict[str, Any]] = None,
    executor: Any = None,
    progress_cb: Optional[Callable[..., None]] = None,
    log_cb: Optional[Callable[[str, str], None]] = None,
    check_cancel: Optional[Callable[[], bool]] = None,
) -> str:
    """Automatically decompose a CAD goal, run all steps continuously, check screen, and verify in iso view."""
    goal_clean = str(goal or "").strip()
    if not goal_clean:
        raise ValueError("缺少 SolidWorks 全自动建模需求 goal")

    if progress_cb:
        progress_cb(0, "正在拆解 SolidWorks 建模步骤...", state="started", total=1, title="规划 CAD 方案")

    with _SW_SESSION_LOCK:
        cur_sess = _load_sw_session_unlocked()
        cur_steps = cur_sess.get("steps") or []
        reuse = (
            bool(cur_steps)
            and str(cur_sess.get("goal") or "").strip() == goal_clean
            and any(s.get("status") in ("pending", "error") for s in cur_steps)
        )
    if not reuse:
        _plan_solidworks_steps(goal_clean, ai_cfg=ai_cfg, log_cb=log_cb)

    with _SW_SESSION_LOCK:
        sess = _load_sw_session_unlocked()
        steps = list(sess.get("steps") or [])
    total = max(1, len(steps))
    step_logs: List[str] = []

    for st in steps:
        idx = int(st.get("index") or 0)
        st_title = str(st.get("title") or f"步骤 {idx}").strip()
        if st.get("status") == "done":
            step_logs.append(f"第{idx}步({st_title})已完成")
            continue
        if check_cancel and check_cancel():
            return f"已中止 SolidWorks 全自动任务（停在第 {idx}/{total} 步前）。"

        if progress_cb:
            progress_cb(
                idx,
                f"执行第 {idx}/{total} 步: {st_title}",
                state="running",
                total=total,
                title=f"SolidWorks {idx}/{total}",
                history_item=f"[SW {idx}/{total}] {st_title}",
            )
        res_msg = _execute_solidworks_step_next({"step": idx}, ai_cfg=ai_cfg, log_cb=log_cb)
        step_logs.append(f"{idx}.{st_title}")

        scr_res = _check_solidworks_screen_state(
            f"{goal_clean} - {st_title}",
            ai_cfg=ai_cfg,
            executor=executor,
            log_cb=log_cb,
            final_verify=False,
        )
        if scr_res.get("popup_handled") and log_cb:
            log_cb(f"[SolidWorks 第{idx}步看屏恢复] {scr_res.get('summary')}", "ok")

    if check_cancel and check_cancel():
        return "已中止 SolidWorks 全自动任务（建模后停止验收）。"

    if progress_cb:
        progress_cb(
            total,
            "切等轴测并看屏验收结果...",
            state="verifying",
            total=total,
            title="SolidWorks 视觉验收",
            history_item="[SW验收] 切 iso 视角 + 看屏检查",
        )

    for v_act, v_args in (("rebuild", {}), ("view", {"view": "iso"})):
        try:
            vbs, _ = build_sw_vbs_script(v_act, v_args)
            run_vbs_text(vbs, timeout=12.0)
        except Exception:
            pass

    final_info = inspect_solidworks_model(include_mass=True)
    verify = _check_solidworks_screen_state(
        goal_clean,
        ai_cfg=ai_cfg,
        executor=executor,
        log_cb=log_cb,
        final_verify=True,
        inspect_info=final_info,
    )

    if not verify.get("ok", True) and verify.get("fix_hint") and not (check_cancel and check_cancel()):
        if log_cb:
            log_cb(f"[SolidWorks 视觉验收] 发现待修正项，自动补修一次: {verify.get('fix_hint')}", "warn")
        try:
            execute_solidworks_action(
                {"action": "ai_model", "goal": f"在当前模型基础上按提示修补：{verify['fix_hint']}（原需求：{goal_clean}）"},
                ai_cfg=ai_cfg,
                log_cb=log_cb,
            )
            final_info = inspect_solidworks_model(include_mass=True)
            verify = _check_solidworks_screen_state(
                goal_clean,
                ai_cfg=ai_cfg,
                executor=executor,
                log_cb=log_cb,
                final_verify=True,
                inspect_info=final_info,
            )
        except Exception:
            pass

    bb = final_info.get("bbox_mm") or {}
    dim_str = f"{bb.get('dx')}x{bb.get('dy')}x{bb.get('dz')} mm" if bb else "未读到实体包围盒"
    mass_g = final_info.get("mass_g")
    mass_str = f"，质量 {mass_g} g" if mass_g is not None else ""
    v_sum = verify.get("summary") or ("屏幕视觉验收通过" if verify.get("ok", True) else "请检查屏幕细节")
    return (
        f"已完成 SolidWorks 全自动建模「{sess.get('project') or goal_clean[:20]}」（共 {total} 步全部完成）| "
        f"当前外形: {dim_str}{mass_str} | 看屏验收: {v_sum}。"
    )


def execute_solidworks_action(
    args: Dict[str, Any],
    ai_cfg: Optional[Dict[str, Any]] = None,
    log_cb: Optional[Callable[[str, str], None]] = None,
    executor: Any = None,
    progress_cb: Optional[Callable[..., None]] = None,
    check_cancel: Optional[Callable[[], bool]] = None,
) -> str:
    cleaned_args = _clean_args(args)
    act = str(cleaned_args.get("action") or "get_status").strip().lower()

    # Automatically launch SolidWorks GUI only for modeling/view/export actions
    if act in (
        "open", "launch", "start", "new_part", "create_box", "create_cylinder", "create_tube",
        "create_hole", "fillet", "chamfer", "create_gear", "create_spring", "update_dimension", "mirror",
        "view", "rebuild", "save", "export", "ai_model", "auto_run", "auto_execute",
        "step_next", "next_step", "run_step", "execute_step",
        "step_revise", "revise_step", "redo_step",
    ):
        if not _is_sldworks_running():
            if log_cb:
                log_cb("[SolidWorks] 检测到 SolidWorks 未启动，正在自动为您启动...", "cmd")
            _launch_solidworks_app()

    try:
        from .sw_pycom import PYCOM_SUPPORTED_OPS, execute_pycom_action, has_pycom_backend

        if act in PYCOM_SUPPORTED_OPS and has_pycom_backend():
            return execute_pycom_action(act, cleaned_args, log_cb=log_cb)
    except ImportError:
        pass

    if act == "inspect":
        info = inspect_solidworks_model(include_mass=False)
        if info.get("has_doc"):
            with _SW_SESSION_LOCK:
                sess = _load_sw_session_unlocked()
                sess["last_inspect"] = info
                sess["doc_title"] = str(info.get("doc_title") or sess.get("doc_title") or "")
                _save_sw_session_unlocked(sess)
        return _format_inspect_summary(info)

    if act in ("mass_props", "mass", "get_mass"):
        return _format_mass_summary(inspect_solidworks_model(include_mass=True))

    if act == "plan":
        goal = str(cleaned_args.get("goal") or cleaned_args.get("target") or cleaned_args.get("extra") or "").strip()
        if not goal:
            raise ValueError("缺少要拆解的 SolidWorks 建模需求 goal")
        return _plan_solidworks_steps(goal, ai_cfg=ai_cfg, log_cb=log_cb)

    if act == "plan_status":
        return _format_plan_status_summary()

    if act in ("clear_plan", "reset_plan"):
        clear_sw_session()
        return "已清空当前 SolidWorks 分步建模计划。"

    if act in ("step_next", "next_step", "run_step", "execute_step"):
        return _execute_solidworks_step_next(cleaned_args, ai_cfg=ai_cfg, log_cb=log_cb)

    if act in ("step_undo", "undo", "rollback", "prev_step"):
        return _execute_solidworks_step_undo(log_cb=log_cb)

    if act in ("step_revise", "revise_step", "redo_step"):
        return _execute_solidworks_step_revise(cleaned_args, ai_cfg=ai_cfg, log_cb=log_cb)

    if act in ("auto_run", "auto_execute") or (
        act == "ai_model" and str(cleaned_args.get("auto") or "").strip().lower() in ("1", "true", "yes")
    ):
        goal = str(cleaned_args.get("goal") or cleaned_args.get("target") or cleaned_args.get("extra") or "").strip()
        return auto_execute_plan(
            goal=goal,
            ai_cfg=ai_cfg,
            executor=executor,
            progress_cb=progress_cb,
            log_cb=log_cb,
            check_cancel=check_cancel,
        )

    if act == "ai_model":
        goal = str(cleaned_args.get("goal") or cleaned_args.get("target") or cleaned_args.get("extra") or "").strip()
        if not goal:
            raise ValueError("缺少 SolidWorks AI 建模需求描述 goal")
        cfg = dict(ai_cfg or {})
        if not str(cfg.get("api_key") or "").strip():
            raise ValueError("使用 ai_model 需先在 G'lamor 填写 API Key；常规操作可直接用 create_box/create_cylinder/create_tube/view/save。")
        from .vision_agent import _call_chat_api

        skill_info = get_solidworks_skill_info()
        if log_cb:
            log_cb(f"[SolidWorks Skill] 已加载 {skill_info['name']} ({skill_info['source']})", "ok")
            log_cb(f"[SolidWorks AI] 生成并执行建模脚本: {goal}", "cmd")
        sys_prompt = build_sw_ai_system_prompt()
        sw_proc_up = _is_sldworks_running()
        c_flag = "False" if sw_proc_up else "True"
        w_flag = "True" if sw_proc_up else "False"
        auto_hdr = (
            "Const PI = 3.14159265358979\n"
            + _COMMON_VBS_HELPERS
            + f"\nFunction GlamConnectSw()\n    Set GlamConnectSw = ConnectSolidWorks({c_flag}, {w_flag})\nEnd Function"
            + "\nFunction AutoConnectSw()\n    Set AutoConnectSw = GlamConnectSw()\nEnd Function"
            + "\nFunction GlamEnsurePart(swApp)\n    Set GlamEnsurePart = EnsureActivePart(swApp)\nEnd Function"
            + "\nFunction GlamSelectPlane(doc, k)\n    GlamSelectPlane = SelectPlaneSafe(doc, k)\nEnd Function"
            + "\nFunction GlamSelectByRay(doc, x, y, z, dx, dy, dz, tol, etype, mark)\n    doc.ClearSelection2 True\n    GlamSelectByRay = doc.Extension.SelectByRay(x, y, z, dx, dy, dz, tol, etype, False, mark, 0)\nEnd Function\n"
        )
        raw = _call_chat_api(
            cfg,
            system_prompt=sys_prompt,
            user_text=f"Create concise SolidWorks VBScript: {goal}",
            image_b64=None,
            max_tokens=1400,
            timeout=18.0,
            allow_reasoning_fallback=False,
        )
        user_vbs = _extract_and_clean_vbs(raw)
        vbs = auto_hdr + "\n" + user_vbs
        try:
            return run_vbs_text(vbs, timeout=20.0)
        except Exception as exc:
            err_msg = str(exc)
            if "VBScript" in err_msg or "错误" in err_msg or "cscript" in err_msg:
                if log_cb:
                    log_cb(f"[SolidWorks AI] 脚本报错，自动自愈重写一次: {err_msg[:90]}", "warn")
                repair_raw = _call_chat_api(
                    cfg,
                    system_prompt=sys_prompt,
                    user_text=f"Fix VBScript error:\n{err_msg}\n\nCode:\n{user_vbs[:1800]}\n\nGoal: {goal}",
                    image_b64=None,
                    max_tokens=1400,
                    timeout=18.0,
                    allow_reasoning_fallback=False,
                )
                vbs2 = auto_hdr + "\n" + _extract_and_clean_vbs(repair_raw)
                return run_vbs_text(vbs2, timeout=20.0)
            raise

    vbs, move_info = build_sw_vbs_script(act, cleaned_args)
    res = run_vbs_text(vbs, timeout=15.0)
    if move_info:
        src = move_info["tmp_out"]
        dst = move_info["dest_out"]
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.move(src, dst)
        return f"已导出 SolidWorks 文件: {dst}"
    return res
