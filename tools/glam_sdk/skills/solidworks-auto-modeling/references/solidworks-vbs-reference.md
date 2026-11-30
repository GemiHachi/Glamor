# SolidWorks VBScript Reference

## Stable Initialization

```vbscript
Set swApp = CreateObject("SldWorks.Application")
swApp.Visible = True
swApp.NewPart
Set model = swApp.ActiveDoc
If model Is Nothing Then WScript.Quit 1
```

Save and close:

```vbscript
status = model.SaveAs3(outputPath, 0, 2)
swApp.CloseDoc model.GetTitle
```

## Sketch APIs

All coordinates are meters.

| Operation | API | Notes |
|---|---|---|
| Enter/exit sketch | `model.SketchManager.InsertSketch True` | Toggle sketch mode |
| Corner rectangle | `CreateCornerRectangle x1,y1,z1,x2,y2,z2` | Verified |
| Center rectangle | `CreateCenterRectangle cx,cy,cz,halfW,halfH,0` | Verified |
| Circle by radius | `CreateCircleByRadius cx,cy,cz,radius` | Verified |
| Circle through point | `CreateCircle cx,cy,cz,px,py,pz` | Verified |
| Line | `CreateLine x1,y1,z1,x2,y2,z2` | Verified |
| Centerline | `CreateCenterLine x1,y1,z1,x2,y2,z2` | Required for revolve |
| Polygon | `CreatePolygon cx,cy,cz,dx,dy,dz,sides,inscribed` | Verified |
| Sketch point | `CreatePoint x,y,z` | Verified |
| Straight slot | `CreateSketchSlot(...)` | 14 parameters from macro |
| Dimension | `AddDimension2(x,y,z)` then `Parameter("D1@...").SystemValue=val` | Avoid tree names when possible |

## Feature APIs

| Feature | API | Argument Count | Notes |
|---|---|---:|---|
| Boss extrude | `FeatureExtrusion2(...)` | 24 | Use macro signature |
| Cut extrude | `FeatureCut4(...)` | 27 | Macro recording found 27 args |
| Boss revolve | `FeatureRevolve2(..., False, ...)` | 20 | Param #4 false |
| Cut revolve | `FeatureRevolve2(..., True, ...)` | 20 | Param #4 true |
| Sweep | `CreateDefinition(17)` + `CreateFeature` | definition | String `"Sweep"` failed in late binding |
| Fillet | `FeatureFillet3(2, r, 0,0, 0,0,0, Empty...)` | 12 | Use `Empty` optionals |
| Chamfer | `InsertFeatureChamfer(4, 1, w, angle, 0,0,0,0)` | 9 | Verified |

## HoleWizard5

Select the target face first, then call `HoleWizard5`. Do not prebuild sketch points unless the macro proves they are needed. Use `-1` for geometry parameters when you want SolidWorks standard defaults instead of custom dimensions.

| holeType | Meaning | fastenerIndex | endCond | Status |
|---:|---|---:|---:|---|
| 0 | Counterbore | 361 | 0 blind | Verified |
| 1 | Countersink | 366 | 1 through all | Verified |
| 4 | Tapped hole | 359 | 1 through all | Verified |

If a report says four hole types but only three are listed, treat the fourth as unverified until a recorded macro is available.

## Patterns Through CreateDefinition

| Pattern | CreateDefinition | Required selection marks |
|---|---:|---|
| Circular pattern | `CreateDefinition(5)` | seed feature `mark=4`, circular edge/axis `mark=1` |
| Linear pattern | `CreateDefinition(6)` | seed feature `mark=4`, D1 edge `mark=1`, D2 edge `mark=2` |

Circular pattern `Spacing` is the total angular span in radians, not the per-instance gap. Full 360 degree spacing is `2 * PI`.

Linear pattern properties use D1/D2 prefixes. Circular pattern properties are one-directional.

## CreateDefinition Integers

| Integer | Enum | Feature |
|---:|---|---|
| 1 | `swFmFillet` | Fillet |
| 5 | `swFmCirPattern` | Circular pattern |
| 6 | `swFmLPattern` | Linear pattern |
| 12 | `swFmBoss` | Boss extrude |
| 13 | `swFmCut` | Cut extrude |
| 15 | `swFmRevolution` | Boss revolve |
| 16 | `swFmRevCut` | Cut revolve |
| 17 | `swFmSweep` | Sweep |
| 18 | `swFmSweepCut` | Sweep cut |

## Selection

Use `SelectByID2` for named planes:

```vbscript
ok = model.Extension.SelectByID2("Front Plane", "PLANE", 0,0,0, False, 0, Nothing, 0)
```

Use `SelectByRay` for faces and edges when coordinate-based selection is more stable:

```vbscript
ok = model.Extension.SelectByRay(x,y,z, dx,dy,dz, tolerance, 2, False, mark, 0)
```

Common entity type values:

- `1`: edges
- `2`: faces

If `SelectByRay` fails, move the ray origin to a clearly outside point, aim through the target, and increase tolerance.

## Chinese Names and Encoding

VBScript on Chinese Windows usually expects ANSI/GBK source. UTF-8 scripts containing Chinese text may fail with misleading parse errors such as "unterminated string constant".

Use `ChrW()` for localized plane names when needed:

```vbscript
frontPlane = ChrW(&H524D) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
rightPlane = ChrW(&H53F3) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
topPlane = ChrW(&H4E0A) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
```

Safe conversion pattern:

```python
c = open(path, "r", encoding="utf-8").read()
open(path, "w", encoding="gbk").write(c)
```

Never read and write the same file in one expression; opening in write mode truncates first.

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| Python COM type mismatch | Variant/type marshaling | Use VBS/cscript for fragile calls |
| `FeatureFillet2` missing | Version difference | Use `FeatureFillet3` for SW 2025 |
| Edge selection fails | Fragile empty-name `SelectByID2` or COM arrays | Use `SelectByRay` |
| Cut/extrude fails | Wrong argument count | Record macro and preserve signature |
| UTF-8 VBS parse errors | Wrong script encoding | Save as GBK/ANSI |
| `CreateDefinition("Sweep")` returns Nothing | Late binding string not resolved | Use `CreateDefinition(17)` |
| English plane names fail | Localized SolidWorks UI | Try Chinese `ChrW()` plane names |
| Chinese output path save fails | cscript/path encoding | Save to ASCII temp path, move afterward |
| Circular pattern instances cluster | Wrong spacing interpretation | Use total span `2*PI` for full circle |
| HoleWizard marks custom size | Geometry values override standard | Pass `-1` defaults |

