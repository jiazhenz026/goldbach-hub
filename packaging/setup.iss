; Built by packaging/build.sh. Installs only the desktop window; the hub, its data and its settings stay in the project folder.

[Setup]
AppId={{6B0C5D0E-6E0B-4B5E-9B0B-60DBAC000001}
AppName=GDHub
AppVersion={#AppVer}
AppPublisher=GDHub
DefaultDirName={localappdata}\Programs\GoldbachHub
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
OutputDir={#Out}
OutputBaseFilename=GoldbachHub-Setup-{#AppVer}
SetupIconFile=..\web\icon.ico
UninstallDisplayIcon={app}\GoldbachHub.exe
UninstallDisplayName=GDHub
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
AppMutex=goldbach-hub-app
CloseApplications=no
; Otherwise the hub opened from the last page inherits a block on directory junctions and cannot start the uv Python.
RedirectionGuard=no
ShowLanguageDialog=no
[Files]
Source: "{#Dist}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
; the name before 1.4.0
[InstallDelete]
Type: files; Name: "{userprograms}\Goldbach 中心台.lnk"
Type: files; Name: "{userdesktop}\Goldbach 中心台.lnk"
[Icons]
Name: "{userprograms}\GDHub"; Filename: "{app}\GoldbachHub.exe"
Name: "{userdesktop}\GDHub"; Filename: "{app}\GoldbachHub.exe"; Tasks: desk
[Tasks]
Name: desk; Description: "在桌面放一个快捷方式"
[Run]
Filename: "{app}\GoldbachHub.exe"; Description: "现在打开"; Flags: postinstall nowait skipifsilent
[UninstallDelete]
Type: files; Name: "{app}\app.json"
[Messages]
SetupAppTitle=安装
SetupWindowTitle=安装 - %1
UninstallAppTitle=卸载
UninstallAppFullTitle=卸载 %1
ButtonNext=下一步(&N)
ButtonBack=上一步(&B)
ButtonInstall=安装(&I)
ButtonCancel=取消
ButtonFinish=完成(&F)
ButtonOK=确定
ButtonYes=是(&Y)
ButtonNo=否(&N)
ButtonBrowse=浏览(&B)...
ExitSetupTitle=退出安装
ExitSetupMessage=还没有装完。现在退出的话，程序不会安装。%n%n要退出吗？
WizardSelectTasks=附加任务
SelectTasksDesc=还要做什么？
SelectTasksLabel2=选好后点“下一步”。
WizardReady=准备安装
ReadyLabel1=可以开始安装 [name] 了。
ReadyLabel2a=点“安装”开始。
ReadyLabel2b=点“安装”开始。
WizardInstalling=正在安装
InstallingLabel=请稍等。
FinishedHeadingLabel=[name] 安装完成
FinishedLabelNoIcons=已经装好。
FinishedLabel=已经装好，可以从开始菜单打开。
ClickFinish=点“完成”退出。
StatusExtractFiles=正在解压文件...
SetupAppRunningError=GDHub 正在运行。%n%n请先在托盘图标上点右键，选“退出 GDHub”，再点“确定”继续。
UninstallAppRunningError=GDHub 正在运行。%n%n请先在托盘图标上点右键，选“退出 GDHub”，再点“确定”继续。
ConfirmUninstall=要卸载 %1 吗？只删除这个窗口程序，项目文件夹里的 GDHub 和数据都会保留。
UninstalledAll=%1 已卸载。
[Code]
var P: TInputDirWizardPage;
function HubDir(): String;
begin
  Result := ExpandConstant('{param:hub|}');
  if Result = '' then Result := RemoveBackslash(P.Values[0]);
end;
procedure InitializeWizard;
begin
  P := CreateInputDirPage(wpWelcome, 'GDHub 在哪里', '选择项目里的 hub 文件夹',
    '窗口程序会从这个文件夹启动 GDHub。数据和设置都留在那里，不会移动。', False, '');
  P.Add('');
  P.Values[0] := '{#Hub}';
end;
function NextButtonClick(Id: Integer): Boolean;
begin
  Result := True;
  if (Id = P.ID) and not (FileExists(HubDir + '\src\goldbach_hub\hubd.py') and FileExists(HubDir + '\config.example.json')) then begin
    MsgBox('这个文件夹里没有 GDHub（缺 hubd.py 或 config.example.json）。', mbError, MB_OK);
    Result := False;
  end;
end;
procedure CurStepChanged(S: TSetupStep);
var T: String; L: TArrayOfString;
begin
  if S = ssPostInstall then begin
    T := HubDir;
    StringChangeEx(T, '\', '/', True);
    SetArrayLength(L, 1);
    L[0] := '{"hub": "' + T + '"}';
    SaveStringsToUTF8File(ExpandConstant('{app}\app.json'), L, False);
  end;
end;
