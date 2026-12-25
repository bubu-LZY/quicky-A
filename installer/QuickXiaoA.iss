; Quick小A Windows 安装程序
; 默认按当前用户安装（无需管理员权限），以便程序退出后能静默自动安装更新。
; 需要为所有用户安装或配置 Windows 防火墙时，可在管理员命令行使用 /ALLUSERS 安装。
#define MyAppName "Quick小A"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Quick小A"
#define MyAppExeName "QuickXiaoA.exe"

[Setup]
AppId={{7A6E8E2C-5C1F-4D3B-9B7A-2E6F4C8B1D90}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\Quick小A
DefaultGroupName=Quick小A
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=Quick小A-Setup-{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 默认按当前用户安装，不触发 UAC；支持命令行为高级用户切换到所有用户安装
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; 不使用 Restart Manager，避免出现“Setup was unable to automatically close all applications”提示；
; 由下方 PrepareToInstall 静默结束正在运行的 QuickXiaoA 进程。
CloseApplications=no
RestartApplications=no
SetupLogging=yes
UsePreviousAppDir=no
VersionInfoVersion=1.0.0.0
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Quick小A"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\Quick小A"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; 仅在管理员安装模式（如 /ALLUSERS）下配置防火墙入站规则；当前用户安装时由 Windows 首次启动弹窗放行
Filename: "{cmd}"; Parameters: "/c netsh advfirewall firewall delete rule name=""Quick小A"" >nul 2>&1"; Flags: runhidden; Check: AdminMode
Filename: "{cmd}"; Parameters: "/c netsh advfirewall firewall add rule name=""Quick小A"" dir=in action=allow program=""{app}\{#MyAppExeName}"" enable=yes profile=private"; Flags: runhidden; StatusMsg: "正在配置局域网访问..."; Check: AdminMode
; 手动安装：完成页勾选启动
Filename: "{app}\{#MyAppExeName}"; Description: "启动 Quick小A"; Flags: nowait postinstall skipifsilent runascurrentuser; Check: RunAfterManual
; 静默安装（退出时自动更新）：安装完成后自动启动新版本
Filename: "{app}\{#MyAppExeName}"; Flags: nowait runascurrentuser; Check: RunAfterSilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/c netsh advfirewall firewall delete rule name=""Quick小A"" >nul 2>&1"; Flags: runhidden; RunOnceId: "QuickXiaoAFirewall"; Check: AdminMode

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function AdminMode(): Boolean;
begin
  Result := IsAdmin;
end;

function AutoRunEnabled(): Boolean;
begin
  { 自动化测试可传 /NOAUTORUN=1 禁止安装后自动启动 }
  Result := ExpandConstant('{param:NOAUTORUN,0}') <> '1';
end;

function RunAfterManual(): Boolean;
begin
  Result := (not WizardSilent) and AutoRunEnabled();
end;

function RunAfterSilent(): Boolean;
begin
  Result := WizardSilent and AutoRunEnabled();
end;

const
  OldUninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{7A6E8E2C-5C1F-4D3B-9B7A-2E6F4C8B1D90}_is1';

function QueryOldPerMachine(var Uninstaller, InstallDir: String): Boolean;
var
  Cmd, Loc: String;
begin
  Result := False;
  Uninstaller := '';
  InstallDir := '';
  Cmd := '';
  if RegQueryStringValue(HKLM64, OldUninstallKey, 'UninstallString', Cmd) or
     RegQueryStringValue(HKLM, OldUninstallKey, 'UninstallString', Cmd) or
     RegQueryStringValue(HKLM32, OldUninstallKey, 'UninstallString', Cmd) then
  begin
    Uninstaller := RemoveQuotes(Trim(Cmd));
    if FileExists(Uninstaller) then
    begin
      Loc := '';
      if RegQueryStringValue(HKLM64, OldUninstallKey, 'InstallLocation', Loc) or
         RegQueryStringValue(HKLM, OldUninstallKey, 'InstallLocation', Loc) or
         RegQueryStringValue(HKLM32, OldUninstallKey, 'InstallLocation', Loc) then
        InstallDir := Loc;
      Result := True;
    end;
  end;
end;

{ 自动卸载旧版（Program Files 中的按机器安装版本）。返回 True 表示没有旧版或卸载成功 }
function UninstallOldPerMachine(): Boolean;
var
  Uninstaller, InstallDir, Params: String;
  ResultCode: Integer;
  Ok: Boolean;
begin
  Result := True;
  if not QueryOldPerMachine(Uninstaller, InstallDir) then
    exit;
  Log('Found old per-machine install, uninstaller: ' + Uninstaller + ' dir: ' + InstallDir);
  Params := '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART';
  Ok := False;
  ResultCode := -1;
  if IsAdmin then
    Ok := Exec(Uninstaller, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode)
  else
    Ok := ShellExec('runas', Uninstaller, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Log(Format('Old uninstaller executed=%d, exit code=%d', [Ord(Ok), ResultCode]));
  if (not Ok) or (ResultCode <> 0) then
  begin
    Result := False;
    exit;
  end;
  Sleep(600);
  if (InstallDir <> '') and DirExists(InstallDir) then
    DelTree(InstallDir, True, True, True);
  Log('Old per-machine version uninstalled successfully');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  Uninstalled: Boolean;
begin
  { 静默结束正在运行的程序，避免文件被占用或弹出“请关闭程序”提示 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM QuickXiaoA.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(400);
  { 自动卸载旧版（如旧版安装在 Program Files，会请求一次管理员授权） }
  Uninstalled := UninstallOldPerMachine();
  if (not Uninstalled) and (not WizardSilent) then
    MsgBox('未能自动卸载旧版本（可能取消了管理员授权）。' + #13#10 +
      '新版本仍会继续安装到当前用户目录；如系统中仍存在旧版，请在“设置 → 应用”中手动卸载。', mbInformation, MB_OK);
  Result := '';
end;
