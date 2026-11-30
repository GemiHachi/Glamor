' Minimal SolidWorks VBScript part template.
' Keep this template ASCII-only. Convert generated scripts to GBK when needed.

Option Explicit

Const PI = 3.14159265358979
Const swSaveAsCurrentVersion = 0
Const swSaveAsOptions_Silent = 2

Dim swApp, model, ok, feat, status, errors, warnings
Dim outputPath

' Use an ASCII path here. Move to a Chinese path after SaveAs3 if needed.
outputPath = "C:\temp\solidworks_auto_part.SLDPRT"

Set swApp = CreateObject("SldWorks.Application")
swApp.Visible = True
swApp.NewPart
Set model = swApp.ActiveDoc

If model Is Nothing Then
    WScript.Echo "ERROR: No active SolidWorks document."
    WScript.Quit 1
End If

Function FrontPlaneChinese()
    FrontPlaneChinese = ChrW(&H524D) & ChrW(&H89C6) & ChrW(&H57FA) & ChrW(&H51C6) & ChrW(&H9762)
End Function

Function SelectPlaneByKnownNames(doc, englishName, chineseName)
    doc.ClearSelection2 True
    SelectPlaneByKnownNames = doc.Extension.SelectByID2(englishName, "PLANE", 0, 0, 0, False, 0, Nothing, 0)
    If SelectPlaneByKnownNames = False Then
        doc.ClearSelection2 True
        SelectPlaneByKnownNames = doc.Extension.SelectByID2(chineseName, "PLANE", 0, 0, 0, False, 0, Nothing, 0)
    End If
End Function

ok = SelectPlaneByKnownNames(model, "Front Plane", FrontPlaneChinese())

If ok = False Then
    WScript.Echo "ERROR: Failed to select Front Plane or localized equivalent."
    WScript.Quit 1
End If

model.SketchManager.InsertSketch True
model.SketchManager.CreateCenterRectangle 0, 0, 0, 0.05, 0.03, 0
model.SketchManager.InsertSketch True

' Example boss extrude. Preserve the argument count from a recorded macro for
' the target SolidWorks version before reusing this in production.
Set feat = model.FeatureManager.FeatureExtrusion2(True, False, False, 0, 0, 0.02, 0.02, False, False, False, False, 0, 0, False, False, False, False, True, True, True, 0, 0, False)

If feat Is Nothing Then
    WScript.Echo "ERROR: Boss extrude failed."
    WScript.Quit 1
End If

model.ForceRebuild3 False
errors = 0
warnings = 0
On Error Resume Next
status = model.Extension.SaveAs(outputPath, swSaveAsCurrentVersion, swSaveAsOptions_Silent, Nothing, errors, warnings)
If Err.Number <> 0 Then
    Err.Clear
    status = model.SaveAs3(outputPath, swSaveAsCurrentVersion, swSaveAsOptions_Silent)
End If
On Error GoTo 0

' File existence is more reliable than relying only on SaveAs return values.
Dim fso
Set fso = CreateObject("Scripting.FileSystemObject")
If Not fso.FileExists(outputPath) Then
    WScript.Echo "ERROR: SaveAs did not create the file: " & outputPath
    WScript.Quit 1
End If

WScript.Echo "OK: Saved " & outputPath
swApp.CloseDoc model.GetTitle
