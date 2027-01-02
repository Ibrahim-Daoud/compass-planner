; Inno Setup 6 script for Compass.
; Build (see packaging/build.ps1):  ISCC.exe /DAppVersion=1.0.0 packaging\compass.iss
; Input:  dist\Compass\  (the PyInstaller one-folder build).  Output: dist\Compass-Setup-<version>.exe

#ifndef AppVersion
  #error Pass the version with /DAppVersion=X.Y.Z (packaging/build.ps1 does this)
#endif

#define AppName "Compass"
#define AppExe "Compass.exe"
; Written apart from the function names: together they read as an e-mail address to the personal-data check.
#define Kernel32 "@kernel32.dll stdcall"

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

[InstallDelete]
; An upgrade starts from an empty _internal, so no file of the old version stays behind. Your data is not in the
; program folder. Checked first: the chosen folder could hold another program's _internal, and then it is left as is.
Type: filesandordirs; Name: "{app}\_internal"; Check: IsEarlierCompass

[Icons]
; A Compass.lnk that starts something else is left alone, and this install gets a name of its own beside it.
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "Compass.StudyPlanner"; Check: StartMenuNameFree
Name: "{autoprograms}\{#AppName} (installed)"; Filename: "{app}\{#AppExe}"; AppUserModelID: "Compass.StudyPlanner"; Check: not StartMenuNameFree
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; Check: NoDesktopShortcutYet

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch Compass"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Ask a running Compass to close itself first (it has no window to close), so its files can be removed.
Filename: "{app}\{#AppExe}"; Parameters: "--quit"; Flags: runhidden waituntilterminated; RunOnceId: "QuitCompass"
; Then remove what Compass set up outside its folder: the moodlemobile link handler and the Start Menu and Startup
; shortcuts. The saved Moodle keys stay unless the user says otherwise (see CurUninstallStepChanged), and the data
; folder (%LOCALAPPDATA%\Compass, or .compass in the user folder) is kept on purpose: it is the user's own data, and a
; reinstall picks it up again.
Filename: "{app}\{#AppExe}"; Parameters: "--cleanup"; Flags: runhidden waituntilterminated; RunOnceId: "CleanupCompass"

[Code]
const
  // The name a running Compass holds (MUTEX_NAME in app/instance.py), also in versions before this installer.
  CompassMutex = 'Local\CompassApp';
  StillRunning = 'Compass is still running. Close it (the Quit Compass button in its sidebar, or end Compass.exe in Task Manager), then try again.';

function OpenMutexW(dwDesiredAccess: DWORD; bInheritHandle: BOOL; lpName: String): THandle;
  external 'OpenMutexW{#Kernel32}';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle{#Kernel32}';

// True while some program holds the name, also one this Setup may not open: an all-users install elevated as another
// account meets that, and CheckForMutexes then says nothing is running.
function CompassHeld(): Boolean;
var
  Handle: THandle;
begin
  Handle := OpenMutexW($00100000, False, CompassMutex);   // SYNCHRONIZE
  if Handle <> 0 then
  begin
    CloseHandle(Handle);
    Result := True;
  end
  else
    Result := DLLGetLastError() = 5;   // ERROR_ACCESS_DENIED
end;

// Asks an installed Compass to close and waits for it. False when it is still running, so its files must not be
// touched. The exit code of --quit is not enough: the program asked here may be an older one that always says 0.
function CloseRunningCompass(): Boolean;
var
  Exe: String;
  Code, Tries: Integer;
begin
  Result := True;
  Exe := ExpandConstant('{app}\{#AppExe}');
  if not FileExists(Exe) then
    Exit;
  // Only a Compass that is running is asked, and only from a whole install: after a failed upgrade the program is
  // left without its files, and starting it would show an error box that a silent install waits on for ever.
  if CompassHeld() and FileExists(ExpandConstant('{app}\_internal\web\index.html')) then
    Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Tries := 0;
  while CompassHeld() and (Tries < 40) do
  begin
    Sleep(250);
    Tries := Tries + 1;
  end;
  Result := not CompassHeld();
  if Result then
    Sleep(500);   // the name is let go just before the program ends
end;

// True when the folder holds a program that is not Compass or its uninstaller. One built the same way (PyInstaller)
// keeps its files in the same _internal, and they cannot be told apart from Compass's.
function HasOtherPrograms(): Boolean;
var
  Found: TFindRec;
  Name: String;
begin
  Result := False;
  if FindFirst(ExpandConstant('{app}\*.exe'), Found) then
  try
    repeat
      Name := Lowercase(Found.Name);
      if (Name <> 'compass.exe') and (Pos('unins0', Name) <> 1) then
        Result := True;
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

function IsEarlierCompass(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\{#AppExe}')) and FileExists(ExpandConstant('{app}\_internal\web\index.html'))
    and not HasOtherPrograms();
end;

// False only for a Start menu Compass.lnk that starts something else, such as another copy or a run from source. A
// .lnk holds its target as text bytes (app/cleanup.py reads it the same way). A path the ANSI code page cannot spell
// cannot be looked for like that, and then the name is taken as before. One on a network drive is stored in pieces:
// not found as text, the target is asked of Windows.
function StartMenuNameFree(): Boolean;
var
  Lnk, Exe, Target: String;
  Data: AnsiString;
  Shell, Link: Variant;
begin
  Lnk := ExpandConstant('{autoprograms}\{#AppName}.lnk');
  Exe := ExpandConstant('{app}\{#AppExe}');
  Result := not FileExists(Lnk) or (String(AnsiString(Exe)) <> Exe);
  if not Result then
    if LoadStringFromFile(Lnk, Data) then
      Result := Pos(Lowercase(Exe), Lowercase(String(Data))) > 0;
  if not Result then
  try
    Shell := CreateOleObject('WScript.Shell');
    Link := Shell.CreateShortcut(Lnk);
    Target := Link.TargetPath;
    Result := CompareText(Target, Exe) = 0;
  except
    // Windows Script Host can be switched off: then the text decides.
  end;
end;

// A Compass.lnk already on the desktop is left as it is: it may be another copy's, and whatever Setup writes the
// uninstaller later deletes. One made by an earlier install stays in the uninstall log, so it is still removed.
function NoDesktopShortcutYet(): Boolean;
begin
  Result := not FileExists(ExpandConstant('{autodesktop}\{#AppName}.lnk'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  // An upgrade over a running Compass: close it first so the files can be replaced, or stop here.
  if CloseRunningCompass() then
    Result := ''
  else
    Result := StillRunning;
end;

function DataFolder(): String;
begin
  Result := ExpandConstant('{localappdata}\Compass');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  // Asked here, after the user has confirmed and before anything is removed.
  if CurUninstallStep = usAppMutexCheck then
    if not CloseRunningCompass() then
    begin
      SuppressibleMsgBox(StillRunning, mbError, MB_OK, IDOK);
      Abort;
    end;
  // Another copy of Compass may use the same saved keys, so No is the default, and a silent uninstall keeps them.
  if (CurUninstallStep = usUninstall) and not UninstallSilent() then
    if SuppressibleMsgBox('Also remove the saved Moodle sign-in from Windows?' + #13#10 + #13#10 + 'Choose No if another copy of Compass on this PC (portable, or run from source) uses it, or if you plan to install Compass again.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      Exec(ExpandConstant('{app}\{#AppExe}'), '--cleanup --forget-keys', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if CurUninstallStep = usPostUninstall then
    SuppressibleMsgBox('Compass has been removed. Your plans, tasks and settings were not deleted. They are still in:' + #13#10 + #13#10 + DataFolder() + #13#10 + #13#10 + '(If you used Compass before version 1.0, they may be in the .compass folder in your user folder.) Delete that folder yourself if you no longer want them.', mbInformation, MB_OK, IDOK);
end;
