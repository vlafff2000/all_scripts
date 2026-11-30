Attribute VB_Name = "Module1"
Option Explicit

Public Sub PrevStudy()
    MoveStudy -1
End Sub

Public Sub NextStudy()
    MoveStudy 1
End Sub

Private Sub MoveStudy(ByVal direction As Long)
    Dim studies As Range
    Dim i As Long, current As Long, target As Long
    Set studies = ThisWorkbook.Names("LoopStudies").RefersToRange
    current = 0
    For i = 1 To studies.Rows.Count
        If CStr(studies.Cells(i, 1).Value2) = CStr(ActiveSheet.Range("B1").Value2) Then
            current = i
            Exit For
        End If
    Next i
    If current = 0 Then Exit Sub
    target = Application.Max(1, Application.Min(studies.Rows.Count, current + direction))
    ActiveSheet.Range("B1").Value = studies.Cells(target, 1).Value
End Sub
