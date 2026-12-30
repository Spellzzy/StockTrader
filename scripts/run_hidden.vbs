' 无黑框后台运行 Python 定时脚本（避免 Windows 计划任务弹出控制台被误关导致 0xC000013A 中断）
' 用法:
'   wscript.exe //nologo scripts\run_hidden.vbs scripts\scheduled_daily_pick.py --slot pm
'   wscript.exe //nologo scripts\run_hidden.vbs scripts\scheduled_strategy_alert.py

Option Explicit

Dim fso, shell, scriptDir, projectRoot, pyExe, cmd, i, arg
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
projectRoot = fso.GetParentFolderName(scriptDir)
shell.CurrentDirectory = projectRoot

If fso.FileExists(projectRoot & "\venv\Scripts\python.exe") Then
    pyExe = """" & projectRoot & "\venv\Scripts\python.exe"""
ElseIf fso.FileExists(projectRoot & "\.venv\Scripts\python.exe") Then
    pyExe = """" & projectRoot & "\.venv\Scripts\python.exe"""
Else
    pyExe = "python"
End If

If WScript.Arguments.Count = 0 Then
    WScript.Quit 2
End If

cmd = pyExe
For i = 0 To WScript.Arguments.Count - 1
    arg = WScript.Arguments(i)
    If InStr(arg, " ") > 0 Then
        cmd = cmd & " """ & arg & """"
    Else
        cmd = cmd & " " & arg
    End If
Next

' 0 = 隐藏窗口，True = 等待执行结束以便计划任务正确记录退出码
Dim exitCode
exitCode = shell.Run(cmd, 0, True)
WScript.Quit exitCode
