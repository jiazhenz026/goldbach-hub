Set s = CreateObject("WScript.Shell")
d = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
s.CurrentDirectory = d
s.Run """" & d & "\.venv\Scripts\pythonw.exe"" """ & d & "\src\goldbach_hub\app.py""", 0, False
