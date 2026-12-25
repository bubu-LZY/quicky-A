; Quick小A Windows 安装程序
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
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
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
Filename: "{cmd}"; Parameters: "/c netsh advfirewall firewall delete rule name=""Quick小A"" >nul 2>&1"; Flags: runhidden
Filename: "{cmd}"; Parameters: "/c netsh advfirewall firewall add rule name=""Quick小A"" dir=in action=allow program=""{app}\{#MyAppExeName}"" enable=yes profile=private"; Flags: runhidden; StatusMsg: "正在配置局域网访问..."
Filename: "{app}\{#MyAppExeName}"; Description: "启动 Quick小A"; Flags: nowait postinstall skipifsilent runascurrentuser

[UninstallRun]
Filename: "{cmd}"; Parameters: "/c netsh advfirewall firewall delete rule name=""Quick小A"" >nul 2>&1"; Flags: runhidden; RunOnceId: "QuickXiaoAFirewall"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
