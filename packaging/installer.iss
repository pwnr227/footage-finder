#define V GetEnv("APP_VERSION")
[Setup]
AppId={{7B0A2C55-3B0E-4B7C-9A51-F007A6EF1D3A}
AppName=Footage Finder
AppVersion={#V}
AppPublisher=Footage Finder
DefaultDirName={localappdata}\Programs\Footage Finder
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\out
OutputBaseFilename=FootageFinderSetup
SetupIconFile=..\footage\static\icon.ico
UninstallDisplayIcon={app}\icon.ico
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
AppMutex=FootageFinderApp
CloseApplications=yes
[InstallDelete]
Type: filesandordirs; Name: "{app}\python"
[Files]
Source: "..\build\python\*"; DestDir: "{app}\python"; Flags: recursesubdirs ignoreversion
Source: "launch.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\footage\static\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{autoprograms}\Footage Finder"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -X utf8 ""{app}\launch.py"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"; AppUserModelID: "FootageFinder"
Name: "{autodesktop}\Footage Finder"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -X utf8 ""{app}\launch.py"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"; AppUserModelID: "FootageFinder"
[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-I -X utf8 ""{app}\launch.py"""; WorkingDir: "{app}"; Description: "Open Footage Finder"; Flags: nowait postinstall skipifsilent
[UninstallDelete]
Type: filesandordirs; Name: "{app}"
[Code]
procedure CurUninstallStepChanged(S: TUninstallStep);
var D: String;
begin
  D := ExpandConstant('{%USERPROFILE}\.local\share\footage-finder');
  if (S = usPostUninstall) and DirExists(D) and not UninstallSilent then
    if MsgBox('Also delete the search index, the names you added, and the downloaded models?' + #13#10#13#10 + 'Your photos and videos are not affected.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(D, True, True, True);
end;
