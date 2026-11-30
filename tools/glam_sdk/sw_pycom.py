"""
Native Python COM Adapter over vendored `sw_core` primitives (MIT License).

Provides deterministic, topology-aware SolidWorks CAD operations (B-Rep edge
selection, holes & patterns, fillets/chamfers, gears, springs, dimension edits,
and assembly interference check) with thread-safe COM initialization and zero
dependency on external local MCP servers.
"""

from __future__ import annotations

from contextlib import contextmanager
import math
import os
import subprocess
import sys
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple


os.environ.setdefault("SW_AUTO_INSTALL_DEPENDENCIES", "off")


def _ensure_portable_com_paths() -> None:
    """Ensure pywin32 subdirs/DLLs resolve even in isolated/embeddable Portable CPython."""
    for p in list(sys.path):
        if p and os.path.isdir(p) and os.path.isfile(os.path.join(p, "pythoncom.py")):
            for sub in ("win32", os.path.join("win32", "lib"), "pywin32_system32"):
                cand = os.path.join(p, sub)
                if os.path.isdir(cand) and cand not in sys.path:
                    sys.path.append(cand)
            sys32 = os.path.join(p, "pywin32_system32")
            if os.path.isdir(sys32) and hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(sys32)
                except Exception:
                    pass
            break


_ensure_portable_com_paths()

PYCOM_SUPPORTED_OPS = frozenset({
    "inspect_edges",
    "create_hole",
    "fillet",
    "chamfer",
    "create_gear",
    "create_spring",
    "update_dimension",
    "mirror",
    "interference_check",
})

_PLANE_MAP = {
    "front": "Front Plane",
    "front_face": "Front Plane",
    "front plane": "Front Plane",
    "前": "Front Plane",
    "前视": "Front Plane",
    "前视基准面": "Front Plane",
    "top": "Top Plane",
    "top_face": "Top Plane",
    "top plane": "Top Plane",
    "上": "Top Plane",
    "上视": "Top Plane",
    "上视基准面": "Top Plane",
    "right": "Right Plane",
    "right_face": "Right Plane",
    "right plane": "Right Plane",
    "右": "Right Plane",
    "右视": "Right Plane",
    "右视基准面": "Right Plane",
}


def _resolve_plane(raw: Any) -> str:
    val = str(raw or "front").strip()
    return _PLANE_MAP.get(val.lower(), val or "Front Plane")


def _is_sw_proc_up() -> bool:
    if os.name != "nt":
        return False
    try:
        kwargs: Dict[str, Any] = {"capture_output": True, "text": True, "errors": "replace", "timeout": 3.0}
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        p = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/NH"], **kwargs)
        return "SLDWORKS.EXE" in (p.stdout or "").upper()
    except Exception:
        return False


def has_pycom_backend() -> bool:
    """Return True when Windows COM packages and vendored sw_core modules are importable."""
    if os.name != "nt":
        return False
    try:
        _ensure_portable_com_paths()
        import pythoncom  # noqa: F401
        import win32com.client  # noqa: F401
        import comtypes  # noqa: F401
        from .sw_core import sw_connect  # noqa: F401
        return True
    except Exception:
        return False


def _attach_or_launch_sw(create_if_missing: bool) -> Tuple[Any, Any]:
    """Attach to running SldWorks.Application (or launch only when create_if_missing=True)."""
    import win32com.client
    from .sw_core import sw_connect

    sw = None
    if _is_sw_proc_up():
        for prog_id in ("SldWorks.Application", "SldWorks.Application.34", "SldWorks.Application.33", "SldWorks.Application.32"):
            try:
                sw = win32com.client.GetActiveObject(prog_id)
                if sw is not None:
                    break
            except Exception:
                continue
        if sw is None:
            try:
                sw, _ = sw_connect.connect_solidworks(version=None, wait_seconds=5, visible=True)
            except Exception:
                sw = None
    elif create_if_missing:
        sw, _ = sw_connect.connect_solidworks(version=None, wait_seconds=8, visible=True)

    if sw is None:
        return None, None

    try:
        sw.Visible = True
        sw.UserControl = True
    except Exception:
        pass
    model = None
    try:
        model = sw.ActiveDoc
    except Exception:
        model = None
    return sw, model


@contextmanager
def _com_session(create_if_missing: bool = False, need_part: bool = True) -> Iterator[Tuple[Any, Any]]:
    import pythoncom

    pythoncom.CoInitialize()
    try:
        sw, model = _attach_or_launch_sw(create_if_missing=create_if_missing)
        if sw is None:
            raise RuntimeError("SolidWorks 当前未运行，无法执行原生 Python COM 操作")
        if need_part and model is None:
            from .sw_core import sw_connect
            try:
                model = sw_connect.new_document(sw, doc_type="part")
            except Exception:
                sw.NewPart()
                model = sw.ActiveDoc
        yield sw, model
    finally:
        pythoncom.CoUninitialize()


def _refresh_view(model: Any) -> None:
    try:
        model.ForceRebuild3(False)
    except Exception:
        pass
    try:
        model.ShowNamedView2("", 7)
        model.ViewZoomtofit2()
    except Exception:
        pass


def _op_inspect_edges(model: Any, args: Dict[str, Any]) -> str:
    if model is None:
        return "当前没有打开任何 SolidWorks 文档。"
    from .sw_core import sw_edge_select

    descriptors, errors = sw_edge_select.iter_model_edges(model)
    if not descriptors:
        err_note = f" ({errors[0]})" if errors else ""
        return f"当前模型未检测到可用边线{err_note}。"

    edge_spec = args.get("edge_spec")
    if isinstance(edge_spec, dict) and edge_spec:
        filtered, _ = sw_edge_select.filter_edges(descriptors, **edge_spec)
        items = filtered
        scope = f"筛选后匹配 {len(items)}/{len(descriptors)} 条边线"
    else:
        items = descriptors
        scope = f"共 {len(descriptors)} 条几何边线"

    convex_cnt = sum(1 for d in items if d.get("convexity") == "convex")
    concave_cnt = sum(1 for d in items if d.get("convexity") == "concave")
    circ_dias = sorted({round(float(d["diameter_mm"]), 2) for d in items if d.get("is_circle") and d.get("diameter_mm")})
    axis_counts = {"x": 0, "y": 0, "z": 0}
    for d in items:
        vec = d.get("direction")
        if vec and not d.get("is_circle"):
            ax = max((0, 1, 2), key=lambda i: abs(vec[i]))
            if abs(vec[ax]) > 0.98:
                axis_counts[("x", "y", "z")[ax]] += 1

    samples = []
    for d in items[:6]:
        if d.get("is_circle") and d.get("diameter_mm"):
            samples.append(f"#{d['index']}圆(D={round(float(d['diameter_mm']), 2)}mm)")
        else:
            samples.append(f"#{d['index']}(L={round(float(d.get('length_mm') or 0.0), 1)}mm,{d.get('convexity') or 'edge'})")

    circ_txt = f" | 圆边直径(mm): {circ_dias}" if circ_dias else ""
    return (
        f"边线拓扑检查: {scope} | 凸边={convex_cnt}, 凹边={concave_cnt} | "
        f"轴向边 X={axis_counts['x']} Y={axis_counts['y']} Z={axis_counts['z']}"
        f"{circ_txt} | 示例: {', '.join(samples)}"
    )


def _expand_pattern_positions_m(base_xy_m: Tuple[float, float], pattern: Any) -> List[Tuple[float, float]]:
    if not isinstance(pattern, dict):
        return [base_xy_m]
    kind = str(pattern.get("type") or "").strip().lower()
    count = max(1, min(int(pattern.get("count") or 1), 100))
    bx, by = base_xy_m
    if kind == "circular":
        radius_m = float(pattern.get("radius") or pattern.get("radius_mm") or 20.0) / 1000.0
        start_deg = float(pattern.get("start_angle") or 0.0)
        out: List[Tuple[float, float]] = []
        for i in range(count):
            ang = math.radians(start_deg + (360.0 / count) * i)
            out.append((bx + radius_m * math.cos(ang), by + radius_m * math.sin(ang)))
        return out
    if kind == "linear":
        dx_m = float(pattern.get("dx") or pattern.get("dx_mm") or 0.0) / 1000.0
        dy_m = float(pattern.get("dy") or pattern.get("dy_mm") or 0.0) / 1000.0
        return [(bx + dx_m * i, by + dy_m * i) for i in range(count)]
    return [base_xy_m]


def _op_create_hole(model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_connect, sw_hole_features

    mm = sw_connect.mm
    kind = str(args.get("kind") or args.get("hole_type") or "through").strip().lower()
    plane = _resolve_plane(args.get("plane") or args.get("plane_name"))
    cx_mm = float(args.get("x") or 0.0)
    cy_mm = float(args.get("y") or 0.0)
    center_m = (mm(cx_mm), mm(cy_mm))
    dia_mm = float(args.get("diameter") or args.get("hole_diameter") or 6.0)
    pattern = args.get("pattern")

    if kind == "slot":
        x1 = mm(float(args.get("x1") if args.get("x1") is not None else cx_mm - 10.0))
        y1 = mm(float(args.get("y1") if args.get("y1") is not None else cy_mm))
        x2 = mm(float(args.get("x2") if args.get("x2") is not None else cx_mm + 10.0))
        y2 = mm(float(args.get("y2") if args.get("y2") is not None else cy_mm))
        width_mm = float(args.get("width") or dia_mm)
        depth_mm = float(args.get("depth") or 0.0)
        ev = sw_hole_features.create_semicircular_slot(
            model, (x1, y1), (x2, y2), mm(width_mm), mm(depth_mm), plane_name=plane
        )
        _refresh_view(model)
        return f"已在 {plane} 创建半圆端槽 宽{width_mm:g}mm ({ev.get('feature_names')})"

    positions = _expand_pattern_positions_m(center_m, pattern)
    if kind == "counterbore":
        cb_dia = float(args.get("counterbore_diameter") or round(dia_mm * 1.75, 2))
        cb_depth = float(args.get("counterbore_depth") or round(dia_mm * 0.9, 2))
        if len(positions) > 1:
            evs = sw_hole_features.create_hole_pattern(
                model, positions, sw_hole_features.create_counterbore_hole,
                hole_diameter=mm(dia_mm), counterbore_diameter=mm(cb_dia),
                counterbore_depth=mm(cb_depth), plane_name=plane,
            )
            desc = f"{len(evs)} 个沉孔 D{dia_mm:g}/Ø{cb_dia:g}x{cb_depth:g}mm"
        else:
            ev = sw_hole_features.create_counterbore_hole(
                model, center_m, mm(dia_mm), mm(cb_dia), mm(cb_depth), plane_name=plane
            )
            desc = f"沉孔 D{dia_mm:g}/Ø{cb_dia:g}x{cb_depth:g}mm ({ev.get('feature_names')})"
    elif kind == "countersink":
        cs_dia = float(args.get("countersink_diameter") or round(dia_mm * 1.9, 2))
        ang = float(args.get("angle_deg") or 90.0)
        if len(positions) > 1:
            evs = sw_hole_features.create_hole_pattern(
                model, positions, sw_hole_features.create_countersink_hole,
                hole_diameter=mm(dia_mm), countersink_diameter=mm(cs_dia),
                included_angle_deg=ang, plane_name=plane,
            )
            desc = f"{len(evs)} 个沉头孔 D{dia_mm:g}/Ø{cs_dia:g}mm"
        else:
            ev = sw_hole_features.create_countersink_hole(
                model, center_m, mm(dia_mm), mm(cs_dia), included_angle_deg=ang, plane_name=plane
            )
            desc = f"沉头孔 D{dia_mm:g}/Ø{cs_dia:g}mm ({ev.get('feature_names')})"
    elif kind == "blind":
        depth_mm = float(args.get("depth") or 10.0)
        if len(positions) > 1:
            evs = sw_hole_features.create_hole_pattern(
                model, positions, sw_hole_features.create_blind_hole,
                diameter=mm(dia_mm), depth=mm(depth_mm), plane_name=plane,
            )
            desc = f"{len(evs)} 个盲孔 D{dia_mm:g}x深{depth_mm:g}mm"
        else:
            ev = sw_hole_features.create_blind_hole(
                model, center_m, mm(dia_mm), mm(depth_mm), plane_name=plane
            )
            desc = f"盲孔 D{dia_mm:g}x深{depth_mm:g}mm ({ev.get('feature_names')})"
    else:
        if len(positions) > 1:
            evs = sw_hole_features.create_hole_pattern(
                model, positions, sw_hole_features.create_through_hole,
                diameter=mm(dia_mm), plane_name=plane,
            )
            desc = f"{len(evs)} 个通孔 D{dia_mm:g}mm"
        else:
            ev = sw_hole_features.create_through_hole(
                model, center_m, mm(dia_mm), plane_name=plane
            )
            desc = f"通孔 D{dia_mm:g}mm ({ev.get('feature_names')})"

    _refresh_view(model)
    return f"已在 {plane} 确定性创建{desc}"


def _build_edge_spec(args: Dict[str, Any], default_spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(args.get("edge_spec"), dict) and args["edge_spec"]:
        return dict(args["edge_spec"])
    spec: Dict[str, Any] = {}
    for k in (
        "axis", "min_length_mm", "max_length_mm", "circular",
        "diameter_mm", "diameter_tolerance_mm", "position_mm",
        "position_tolerance_mm", "convex_only", "concave_only", "angle_tolerance_deg",
    ):
        if args.get(k) is not None:
            spec[k] = args[k]
    return spec or dict(default_spec or {})


def _op_fillet(model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_connect, sw_edge_select, sw_part

    radius_mm = float(args.get("radius") or args.get("radius_mm") or 2.0)
    edge_spec = _build_edge_spec(args, {"convex_only": True})
    sel = sw_edge_select.select_edges(model, edge_spec, clear_first=True, mark=0)
    if sel.get("status") != "ok":
        raise RuntimeError("; ".join(sel.get("errors") or ["未能选中符合条件的边线"]))
    feat = sw_part.fillet(model, sw_connect.mm(radius_mm))
    if feat is None:
        raise RuntimeError(f"SolidWorks 对选中的 {sel.get('selected_count')} 条边线创建 R{radius_mm:g}mm 圆角失败")
    _refresh_view(model)
    return f"已为 {sel.get('selected_count')} 条语义边线创建 R{radius_mm:g}mm 圆角 ({getattr(feat, 'Name', 'Fillet')})"


def _op_chamfer(model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_connect, sw_edge_select, sw_part

    dist_mm = float(args.get("distance") or args.get("distance_mm") or args.get("width") or 1.0)
    angle_deg = float(args.get("angle_deg") or 45.0)
    edge_spec = _build_edge_spec(args, {"convex_only": True})
    sel = sw_edge_select.select_edges(model, edge_spec, clear_first=True, mark=0)
    if sel.get("status") != "ok":
        raise RuntimeError("; ".join(sel.get("errors") or ["未能选中符合条件的边线"]))
    feat = sw_part.chamfer(model, sw_connect.mm(dist_mm), angle_deg=angle_deg)
    if feat is None:
        raise RuntimeError(f"SolidWorks 对选中的 {sel.get('selected_count')} 条边线创建 {dist_mm:g}mmx{angle_deg:g}° 倒角失败")
    _refresh_view(model)
    return f"已为 {sel.get('selected_count')} 条语义边线创建 {dist_mm:g}mm×{angle_deg:g}° 倒角 ({getattr(feat, 'Name', 'Chamfer')})"


def _op_create_gear(model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_gear

    module_mm = float(args.get("module") or args.get("module_mm") or 2.0)
    teeth = int(args.get("teeth") or 20)
    width_mm = float(args.get("width") or args.get("face_width_mm") or 10.0)
    bore_mm = float(args.get("bore_diameter") or args.get("bore_diameter_mm") or args.get("inner_dia") or 0.0)
    pa_deg = float(args.get("pressure_angle") or args.get("pressure_angle_deg") or 20.0)
    plane = _resolve_plane(args.get("plane") or args.get("plane_name"))

    spec = sw_gear.SpurGearSpec(
        module_mm=module_mm,
        teeth=teeth,
        face_width_mm=width_mm,
        pressure_angle_deg=pa_deg,
        bore_diameter_mm=bore_mm,
    )
    feat, ev = sw_gear.create_external_spur_gear(model, spec, plane_name=plane)
    _refresh_view(model)
    dims = ev.get("dimensions_mm") or {}
    return (
        f"已确定性创建标准直齿轮 m={module_mm:g} z={teeth} 齿宽{width_mm:g}mm "
        f"(分度圆Ø{dims.get('pitch_diameter'):g}mm, 齿顶圆Ø{dims.get('outside_diameter'):g}mm, "
        f"特征={getattr(feat, 'Name', 'Gear')})"
    )


def _op_create_spring(sw: Any, model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_connect, sw_spring

    try:
        bodies = tuple(sw_connect.get_com_member(model, "GetBodies2", 0, False) or ())
    except Exception:
        bodies = ()
    if bodies or bool(args.get("new_part")):
        try:
            model = sw_connect.new_document(sw, doc_type="part")
        except Exception:
            sw.NewPart()
            model = sw.ActiveDoc

    wire_mm = float(args.get("wire_diameter") or args.get("wire_diameter_mm") or 2.0)
    mean_mm = float(args.get("mean_diameter") or args.get("mean_diameter_mm") or 20.0)
    height_mm = float(args.get("height") or args.get("helix_height") or args.get("helix_height_mm") or 40.0)
    turns = float(args.get("turns") or 6.0)
    cw = bool(args.get("clockwise", False))
    plane = _resolve_plane(args.get("plane") or args.get("plane_name"))

    spec = sw_spring.OpenHelicalSpringSpec(
        wire_diameter_mm=wire_mm,
        mean_diameter_mm=mean_mm,
        helix_height_mm=height_mm,
        turns=turns,
        clockwise=cw,
    )
    res = sw_spring.create_open_helical_spring(model, spec, plane_name=plane)
    _refresh_view(model)
    return f"已确定性创建螺旋弹簧 线径{wire_mm:g}mm 中径{mean_mm:g}mm 行程{height_mm:g}mm 圈数{turns:g} ({res.get('helix_feature', 'Spring')})"


def _op_update_dimension(model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_document_data

    dim_name = str(args.get("dimension_name") or args.get("dimension") or args.get("target") or "").strip()
    if not dim_name:
        raise ValueError("缺少尺寸名称 dimension_name（例如 D1@草图1）")
    val_raw = args.get("value_mm") if args.get("value_mm") is not None else args.get("value")
    if val_raw is None:
        raise ValueError("缺少目标毫米数值 value_mm")
    val_mm = float(val_raw)
    ev = sw_document_data.update_dimension_mm(model, dim_name, val_mm, rebuild=True, save=False)
    _refresh_view(model)
    return f"已将尺寸 {dim_name} 修改为 {ev.get('value_mm', val_mm)} mm 并重建模型"


def _op_mirror(model: Any, args: Dict[str, Any]) -> str:
    from .sw_core import sw_part

    feat_name = str(args.get("feature_name") or args.get("feature") or args.get("target") or "").strip()
    if not feat_name:
        raise ValueError("缺少待镜像特征名 feature_name")
    mirror_plane = _resolve_plane(args.get("mirror_plane") or args.get("plane") or "right")
    feat = sw_part.mirror_feature(model, feat_name, mirror_plane)
    if feat is None:
        raise RuntimeError(f"镜像特征「{feat_name}」到 {mirror_plane} 失败")
    _refresh_view(model)
    return f"已将特征「{feat_name}」沿 {mirror_plane} 完成镜像 ({getattr(feat, 'Name', 'Mirror')})"


def _op_interference_check(model: Any, args: Dict[str, Any]) -> str:
    if model is None:
        return "当前没有打开任何 SolidWorks 文档。"
    try:
        dtype = int(model.GetType())
    except Exception:
        dtype = 0
    if dtype != 2:
        return "干涉检查仅适用于装配体 (.SLDASM)，当前活动文档不是装配体。"
    from .sw_core import sw_measure

    ev = sw_measure.inspect_interference(
        model,
        treat_coincidence_as_interference=bool(args.get("treat_coincidence", False)),
        include_volume=True,
    )
    cnt = int(ev.get("interference_count") or 0)
    if cnt == 0:
        return f"装配体「{model.GetTitle()}」干涉检查通过：0 处实体干涉。"
    details = []
    for item in (ev.get("interferences") or [])[:5]:
        comps = item.get("components") or []
        vol = item.get("volume_mm3")
        details.append(f"{' 与 '.join(comps)}" + (f" ({round(float(vol), 2)} mm³)" if vol is not None else ""))
    return f"装配体「{model.GetTitle()}」检测到 {cnt} 处干涉: {'; '.join(details)}"


def execute_pycom_action(
    action: str,
    args: Dict[str, Any],
    log_cb: Optional[Callable[[str, str], None]] = None,
) -> str:
    """Execute one deterministic SolidWorks operation via vendored `sw_core` COM primitives."""
    act = str(action or "").strip().lower()
    if act not in PYCOM_SUPPORTED_OPS:
        raise ValueError(f"不支持的 PyCOM 动作: {act}")

    read_only = act in ("inspect_edges", "interference_check")
    create_if_missing = not read_only
    need_part = not read_only and act != "interference_check"

    with _com_session(create_if_missing=create_if_missing, need_part=need_part) as (sw, model):
        if act == "inspect_edges":
            return _op_inspect_edges(model, args)
        if act == "interference_check":
            return _op_interference_check(model, args)
        if log_cb:
            log_cb(f"[SolidWorks PyCOM] 执行确定性动作: {act}", "cmd")
        if act == "create_hole":
            return _op_create_hole(model, args)
        if act == "fillet":
            return _op_fillet(model, args)
        if act == "chamfer":
            return _op_chamfer(model, args)
        if act == "create_gear":
            return _op_create_gear(model, args)
        if act == "create_spring":
            return _op_create_spring(sw, model, args)
        if act == "update_dimension":
            return _op_update_dimension(model, args)
        if act == "mirror":
            return _op_mirror(model, args)

    raise ValueError(f"未实现的 PyCOM 动作: {act}")
