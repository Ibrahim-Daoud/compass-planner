' Double-click to open Compass. Starts the local server with no console window and opens it in your browser.
' If Compass is already running, this just opens the browser tab. Logs: the Compass data folder, compass.log
' (%LOCALAPPDATA%\Compass, or %USERPROFILE%\.compass if you used Compass before that folder moved).
' With /background (the "Start with Windows" shortcut in Settings > Alerts) it starts the
' server without opening a browser tab.
' This is the launcher for running Compass from its source folder; the installed app has Compass.exe instead.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
extra = ""
If WScript.Arguments.Count > 0 Then
    If LCase(WScript.Arguments(0)) = "/background" Then extra = " --background"
End If
sh.CurrentDirectory = here
sh.Run "pythonw.exe """ & here & "\compass_main.py""" & extra, 0, False
