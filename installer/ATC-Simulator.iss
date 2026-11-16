#define AppName "ATC Simulator"
#define AppVersion "0.1.0"
#define AppPublisher "ATC Simulator"
#define AppExeName "ATC-Simulator.exe"
#define BuildDir "..\dist\ATC-Simulator"

[Setup]
AppId={{A7CBE83E-09E5-4D16-9352-2026A7D5C003}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={code:GetDefaultInstallDir}
DefaultGroupName=ATC Simulator
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE
SetupIconFile=..\assets\atc-simulator.ico
UninstallDisplayIcon={app}\{#AppExeName}
OutputDir=..\dist\installer
OutputBaseFilename=ATC-Simulator-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion=0.1.0.0
VersionInfoProductVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription=ATC Simulator Windows Installer
CloseApplications=yes
RestartApplications=no
Uninstallable=yes
UninstallDisplayName={#AppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\ATC Simulator"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\ATC Simulator"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Code]
function GetDefaultInstallDir(Param: String): String;
var
  LocalAppDataPath: String;
begin
  LocalAppDataPath := GetEnv('LOCALAPPDATA');
  if LocalAppDataPath = '' then
    LocalAppDataPath := ExpandConstant('{userappdata}');
  Result := AddBackslash(LocalAppDataPath) + 'Programs\ATC Simulator';
end;
