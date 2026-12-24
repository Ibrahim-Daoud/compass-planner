; Inno Setup 6 script for Compass.
; Build (see packaging/build.ps1):  ISCC.exe /DAppVersion=1.0.0 packaging\compass.iss
; Input:  dist\Compass\  (the PyInstaller one-folder build).  Output: dist\Compass-Setup-<version>.exe

#ifndef AppVersion
  #error Pass the version with /DAppVersion=X.Y.Z (packaging/build.ps1 does this)
#endif

#define AppName "Compass"
#define AppExe "Compass.exe"

[Setup]
; Fixed for ever: this is how Windows and Inno Setup recognise the app when upgrading or uninstalling.
AppId={{E3F80B04-468D-4CF2-8B58-0A7EB1813354}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Compass
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
SetupIconFile=..\web\img\compass.ico
; Per-user by default ({localappdata}\Programs\Compass); the dialog lets people choose all users instead.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=no
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Compass-Setup-{#AppVersion}
#if FileExists(SourcePath + "..\LICENSE")
LicenseFile=..\LICENSE
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\Compass\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "Compass.StudyPlanner"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch Compass"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Ask a running Compass to close itself first (it has no window to close), so its files can be removed.
Filename: "{app}\{#AppExe}"; Parameters: "--quit"; Flags: runhidden waituntilterminated; RunOnceId: "QuitCompass"
; Then remove what Compass set up outside its folder: the moodlemobile link handler, the Start Menu and Startup
; shortcuts and the saved Moodle keys. The data folder (%LOCALAPPDATA%\Compass) is kept on purpose: it is the user's
; own data, and a reinstall picks it up again.
Filename: "{app}\{#AppExe}"; Parameters: "--cleanup"; Flags: runhidden waituntilterminated; RunOnceId: "CleanupCompass"

[Code]
procedure QuitRunningCompass();
var
  Exe: String;
  Code: Integer;
begin
  Exe := ExpandConstant('{app}\{#AppExe}');
  if FileExists(Exe) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  // An upgrade over a running Compass: close it first so the files can be replaced.
  QuitRunningCompass();
  Result := '';
end;

function DataFolder(): String;
begin
  Result := ExpandConstant('{localappdata}\Compass');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    SuppressibleMsgBox('Compass has been removed. Your plans, tasks and settings were not deleted. They are still in:' + #13#10 + #13#10 + DataFolder() + #13#10 + #13#10 + '(If you used Compass before version 1.0, they may be in the .compass folder in your user folder.) Delete that folder yourself if you no longer want them.', mbInformation, MB_OK, IDOK);
end;
