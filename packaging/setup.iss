; Built by packaging/build.sh. Installs the desktop window, and the hub itself into PROJECT\hub.
; A hub that is a git checkout is left alone: it is updated with git.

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
Source: "{#Hub}\*"; DestDir: "{code:HubDir}"; Flags: recursesubdirs ignoreversion; Check: not IsCheckout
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
ConfirmUninstall=要卸载 %1 吗？你的数据、设置和项目文件夹里的其他内容都会保留。
UninstalledAll=%1 已卸载。
[Code]
var P: TInputDirWizardPage;
function HubDir(Param: String): String;
begin
  Result := ExpandConstant('{param:hub|}');
  if Result = '' then Result := RemoveBackslash(P.Values[0]) + '\hub';
end;
function IsCheckout(): Boolean;
begin
  Result := DirExists(HubDir('') + '\.git') or FileExists(HubDir('') + '\.git');
end;
{ The project folder of an earlier installation, from {"hub": "C:/x/hub"}. }
function Earlier(): String;
var L: TArrayOfString; S: String; I: Integer;
begin
  Result := '';
  if not LoadStringsFromFile(ExpandConstant('{localappdata}\Programs\GoldbachHub\app.json'), L) then Exit;
  if GetArrayLength(L) = 0 then Exit;
  S := L[0];
  I := Pos('"hub": "', S);
  if I = 0 then Exit;
  S := Copy(S, I + 8, Length(S));
  S := Copy(S, 1, Pos('"', S) - 1);
  StringChangeEx(S, '/', '\', True);
  if DirExists(S) and (CompareText(ExtractFileName(S), 'hub') = 0) then Result := ExtractFileDir(S);
end;
procedure InitializeWizard;
begin
  P := CreateInputDirPage(wpWelcome, '装在哪里', '选择一个项目文件夹',
    'GDHub 会放在其中的 hub 文件夹，Lean 和题库也会下载到这里，请选空间充足的磁盘。', False, '');
  P.Add('');
  P.Values[0] := Earlier;
  if P.Values[0] = '' then P.Values[0] := ExpandConstant('{%USERPROFILE}\goldbach');
end;
function NextButtonClick(Id: Integer): Boolean;
begin
  Result := True;
  if (Id = P.ID) and DirExists(HubDir('')) and not FileExists(HubDir('') + '\config.example.json') then begin
    MsgBox('这里已经有一个 hub 文件夹，但不是 GDHub。请换一个项目文件夹。', mbError, MB_OK);
    Result := False;
  end;
end;
procedure CurStepChanged(S: TSetupStep);
var T: String; L: TArrayOfString;
begin
  if S = ssPostInstall then begin
    T := HubDir('');
    StringChangeEx(T, '\', '/', True);
    SetArrayLength(L, 1);
    L[0] := '{"hub": "' + T + '"}';
    SaveStringsToUTF8File(ExpandConstant('{app}\app.json'), L, False);
  end;
end;
