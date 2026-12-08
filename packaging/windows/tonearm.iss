; Inno Setup script for Tonearm on Windows. packaging/build.py runs it with:
;   ISCC.exe /DAppVersion=0.2.0 /DSourceDir=dist\Tonearm /DOutputDir=dist /DIconFile=build\tonearm.ico
;            /DOutputName=Tonearm-0.2.0-windows-x86_64-setup
; Installs for the current user by default (no administrator rights needed); the installer offers all users too.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6E4C2F7A-3B1D-4C8E-9A57-2D0F6B1E8C43}
AppName=Tonearm
AppVersion={#AppVersion}
AppVerName=Tonearm {#AppVersion}
AppPublisher=Tonearm contributors
AppPublisherURL=https://github.com/Famenontsoa1/tonearm
DefaultDirName={autopf}\Tonearm
DefaultGroupName=Tonearm
DisableProgramGroupPage=yes
LicenseFile={#SourceDir}\_internal\licenses\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\Tonearm.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes

[Tasks]
Name: "desktopicon"; Description: "Put Tonearm on the desktop"; GroupDescription: "Shortcuts:"; Flags: unchecked
Name: "addtopath"; Description: "Let the command line run Tonearm (adds tonearm-cli to PATH)"; GroupDescription: "Command line:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Tonearm"; Filename: "{app}\Tonearm.exe"
Name: "{autodesktop}\Tonearm"; Filename: "{app}\Tonearm.exe"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "{code:EnvironmentKey}"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Tasks: addtopath; Check: NeedsAddPath(ExpandConstant('{app}'))

[Run]
Filename: "{app}\Tonearm.exe"; Description: "Open Tonearm"; Flags: nowait postinstall skipifsilent

[Code]
function EnvironmentKey(Param: string): string;
begin
  if IsAdminInstallMode then
    Result := 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
  else
    Result := 'Environment';
end;

function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKA, EnvironmentKey(''), 'Path', Paths) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') = 0;
end;
