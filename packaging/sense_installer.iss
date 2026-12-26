; Inno Setup Script for SENSE v5.1.0 (Windows End-User Edition)
#define MyAppName "SENSE"
#define MyAppVersion "5.1.0"
#define MyAppPublisher "Phạm Thành Lâm"
#define MyAppURL "https://github.com/thanhlampro1012/SENSE"
#define MyAppExeName "SENSE.exe"

[Setup]
AppId={{8F5E3B6E-4A2C-4E19-B3D8-2E7B1C4F9A50}
AppMutex=Local\SENSE_SingleInstance
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
SetupIconFile=..\src\sense\data\sense.ico
OutputDir=..\dist\installer
OutputBaseFilename=SENSE-Setup-{#MyAppVersion}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Tự khởi động SENSE (chạy nền trên khay hệ thống) cùng Windows"; GroupDescription: "Tiện ích người dùng:"; Flags: unchecked

[Files]
Source: "..\dist\SENSE\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SENSE"; ValueData: """{app}\{#MyAppExeName}"" --tray"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
