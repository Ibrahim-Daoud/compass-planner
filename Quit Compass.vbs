' Double-click to close Compass. Asks the running Compass to stop itself (POST /api/quit on this computer only).
' Nothing is lost: your data is saved as you work. If Compass is not running, nothing happens.
' Compass in the browser has the same thing: the "Quit Compass" button in the sidebar.
' The port comes from compass.port in the Compass data folder (Compass may not be on 8765); 8765 if it is missing.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
port = "8765"
candidates = Array(sh.ExpandEnvironmentStrings("%COMPASS_HOME%"), sh.ExpandEnvironmentStrings("%LOCALAPPDATA%\Compass"), sh.ExpandEnvironmentStrings("%USERPROFILE%\.compass"))
For Each folder In candidates
    file = folder & "\compass.port"
    If InStr(folder, "%") = 0 Then
        If fso.FileExists(file) Then
            Set f = fso.OpenTextFile(file, 1)
            text = Trim(f.ReadAll)
            f.Close
            If IsNumeric(text) And Len(text) > 0 Then
                port = text
                Exit For
            End If
        End If
    End If
Next
On Error Resume Next
Set http = CreateObject("MSXML2.XMLHTTP")
http.Open "POST", "http://127.0.0.1:" & port & "/api/quit", False
http.setRequestHeader "X-Compass", "1"
http.setRequestHeader "Content-Type", "application/json"
http.Send "{}"
If Err.Number <> 0 Then
    MsgBox "Compass is not running.", 64, "Compass"
Else
    MsgBox "Compass is closed.", 64, "Compass"
End If
