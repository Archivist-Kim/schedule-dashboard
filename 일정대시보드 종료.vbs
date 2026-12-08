' Schedule dashboard - stop the background server.
Option Explicit
Dim wmi, p, n
n = 0
On Error Resume Next
Set wmi = GetObject("winmgmts:\.\root\cimv2")
For Each p In wmi.ExecQuery("Select ProcessId,Name,CommandLine from Win32_Process Where Name='pythonw.exe' or Name='python.exe'")
  If Not IsNull(p.CommandLine) Then
    If InStr(p.CommandLine, "dashboard_server.py") > 0 Then
      p.Terminate
      n = n + 1
    End If
  End If
Next
On Error GoTo 0
MsgBox "Schedule dashboard stopped (" & n & ").", 64, "Schedule dashboard"
