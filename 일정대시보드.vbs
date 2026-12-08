' Schedule dashboard - silent launcher (no console window).
Option Explicit
Dim sh, dir
Set sh = CreateObject("WScript.Shell")
dir = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
sh.CurrentDirectory = dir
sh.Environment("PROCESS")("PYTHONUTF8") = "1"
' If the server is already running it only opens the browser.
sh.Run "pythonw """ & dir & "dashboard_server.py""", 0, False
