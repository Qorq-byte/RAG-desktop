#define RAGDBVersion "0.4.0"

[Setup]
AppId={{E857EDEA-88B7-42C7-B326-C808257216B1}{code:InstallSuffix}
AppName=RAGDB
AppVersion={#RAGDBVersion}
VersionInfoVersion={#RAGDBVersion}.0
VersionInfoProductVersion={#RAGDBVersion}
DefaultDirName={localappdata}\Programs\RAGDB{code:InstallSuffix}
UsePreviousAppDir=not IsInstallCheck
UsePreviousLanguage=no
DefaultGroupName=RAGDB
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=RAGDB-{#RAGDBVersion}-windows-x64-setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\RAGDB.exe
DisableProgramGroupPage=yes

[Files]
Source: "..\dist\RAGDB\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\RAGDB"; Filename: "{app}\RAGDB.exe"; Check: not IsInstallCheck
Name: "{autodesktop}\RAGDB"; Filename: "{app}\RAGDB.exe"; Tasks: desktopicon; Check: not IsInstallCheck

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\RAGDB.exe"; Description: "Launch RAGDB"; Flags: nowait postinstall skipifsilent; Check: not IsInstallCheck

[Code]
// A release check must not reuse a user's uninstall record or shortcuts.
// A normal installation keeps the original AppId and upgrade directory.
function IsInstallCheck: Boolean;
begin
  Result := ExpandConstant('{param:RAGDBInstallCheck|0}') = '1';
end;

function InstallSuffix(Param: String): String;
begin
  if IsInstallCheck then
    Result := '-InstallCheck'
  else
    Result := '';
end;
