Set s = CreateObject("WScript.Shell")
d = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
s.CurrentDirectory = d
s.Run """" & d & "\.venv\Scripts\pythonw.exe"" """ & d & "\app.py""", 0, False
