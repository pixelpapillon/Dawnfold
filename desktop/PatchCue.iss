; Dawnfold (formerly PatchCue News) per-user installer.
;
; Visible window, shortcut, Apps & features, post-install and installer labels
; use Dawnfold. The following names intentionally stay PatchCue so 0.2.0
; upgrades, running instances, user data and signed updates remain compatible:
; - AppId, the install directory, binary name, mutexes, and data paths
;   are unchanged; see the bullets below.
;
; Upgrade contract (0.2.0 and later):
; - AppId and the task names "desktopicon" and "startup" are stable so Inno Setup
;   recognizes the previous install and carries over its directory and task
;   choices (UsePreviousAppDir / UsePreviousTasks) during a silent update.
; - 0.2.0 shortcuts were named "PatchCue News.lnk". [InstallDelete] removes only
;   those three legacy files before [Icons] creates the Dawnfold shortcuts, so
;   an upgrade leaves one shortcut per chosen task and no duplicate startup link.
; - The news database lives in %LOCALAPPDATA%\PatchCue\news.sqlite3, outside
;   {app}, and is never installed, cleaned up or overwritten by this script. No
;   [UninstallDelete] section exists, so uninstall leaves user data in place.
; - After the new files are installed and before the post-install launch, the
;   bundled 0.2.1 Python creates a consistent SQLite online-backup snapshot of
;   the existing database, runs the same schema migration Newsroom applies to
;   the live database on a temporary copy, validates it with backup.validate
;   against NEWS_SCHEMA_VERSION, and only then publishes it as
;   %LOCALAPPDATA%\PatchCue\backups\before-install-<timestamp>.sqlite3.
;   That makes the pre-upgrade backup restorable through the 0.2.1 Backups UI
;   even when the 0.2.0 database was still schema version 1. If an existing
;   database cannot be snapshotted and validated, setup aborts before Dawnfold
;   is launched and the live database is left untouched.
; - PrepareToInstall waits briefly for the running-app mutex to disappear and
;   aborts with a clear message if Dawnfold is still running.
; - Installer asset basenames switch from PatchCue-Setup-<version>-x64.exe to
;   Dawnfold-Setup-<version>-x64.exe at 0.3.0, matching ReleasePolicy.cs and
;   build.ps1. AppId, install paths, task names and switches stay
;   unchanged so 0.3.0 upgrades older installations in place.

; Installer basename rule: PatchCue before 0.3.0, Dawnfold from 0.3.0 onward.
; build.ps1 and this script compute the same rule from /DVersion.
#define VersionMajor Int(Copy(Version, 1, Pos(".", Version) - 1))
#define VersionAfterMajor Copy(Version, Pos(".", Version) + 1)
#define VersionMinor Int(Copy(VersionAfterMajor, 1, Pos(".", VersionAfterMajor) - 1))
#if (VersionMajor > 0) || ((VersionMajor == 0) && (VersionMinor >= 3))
#define InstallerBaseName "Dawnfold-Setup-" + Version + "-x64"
#else
#define InstallerBaseName "PatchCue-Setup-" + Version + "-x64"
#endif


[Setup]
AppId=PatchCue.News
AppName=Dawnfold
AppVersion={#Version}
AppPublisher=Dawnfold
AppComments=A personal newspaper
VersionInfoVersion={#Version}.0
VersionInfoProductVersion={#Version}.0
DefaultDirName={localappdata}\Programs\PatchCue
DefaultGroupName=Dawnfold
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#Output}
OutputBaseFilename={#InstallerBaseName}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
UsePreviousAppDir=yes
UsePreviousTasks=yes
UninstallDisplayIcon={app}\PatchCue.Desktop.exe
CloseApplications=yes
RestartApplications=no
SetupMutex=PatchCue.Setup
AppMutex=Local\PatchCue.News.8765

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "startup"; Description: "Open Dawnfold when I sign in"; Flags: unchecked

[InstallDelete]
; Remove only the exact shortcut files installed by 0.2.0 under the old display
; label, before [Icons] creates the Dawnfold shortcuts.
Type: files; Name: "{userprograms}\PatchCue News.lnk"
Type: files; Name: "{userdesktop}\PatchCue News.lnk"
Type: files; Name: "{userstartup}\PatchCue News.lnk"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Bootstrapper}"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: NeedsWebView

[Icons]
Name: "{userprograms}\Dawnfold"; Filename: "{app}\PatchCue.Desktop.exe"
Name: "{userdesktop}\Dawnfold"; Filename: "{app}\PatchCue.Desktop.exe"; Tasks: desktopicon
Name: "{userstartup}\Dawnfold"; Filename: "{app}\PatchCue.Desktop.exe"; Tasks: startup

[Run]
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; Flags: waituntilterminated; Check: NeedsWebView
Filename: "{app}\PatchCue.Desktop.exe"; Description: "Open Dawnfold"; Flags: nowait postinstall

[Code]
const
  BackupPrefix = 'before-install-';
  NewsDatabaseName = 'news.sqlite3';
  AppMutexName = 'Local\PatchCue.News.8765';
  MutexWaitStep = 250;
  MutexWaitAttempts = 120;

function DataDirectory: String;
begin
  Result := ExpandConstant('{localappdata}\PatchCue');
end;

function DatabasePath: String;
begin
  Result := AddBackslash(DataDirectory) + NewsDatabaseName;
end;

function BackupDirectory: String;
begin
  Result := AddBackslash(DataDirectory) + 'backups';
end;

function PythonExecutable: String;
begin
  Result := ExpandConstant('{app}\python\python.exe');
end;

function ZeroPadded(Value: Integer; Digits: Integer): String;
var
  Text: String;
begin
  Text := IntToStr(Value);
  while Length(Text) < Digits do
    Text := '0' + Text;
  Result := Text;
end;

function NewBackupPath: String;
var
  Stamp: String;
  Attempt: Integer;
  Candidate: String;
begin
  Stamp := GetDateTimeString('yyyymmdd-hhnnss', '-', ':');
  Candidate := BackupPrefix + Stamp + '.sqlite3';
  Attempt := 0;
  while FileExists(AddBackslash(BackupDirectory) + Candidate) and (Attempt < 1000000) do
  begin
    Attempt := Attempt + 1;
    Candidate := BackupPrefix + Stamp + '-' + ZeroPadded(Attempt, 6) + '.sqlite3';
  end;
  Result := AddBackslash(BackupDirectory) + Candidate;
end;

function BackupHelperCode: String;
begin
  Result :=
    'import os, sys; sys.path.insert(0, sys.argv[1]); ' +
    'from pathlib import Path; ' +
    'from patchcue import backup; ' +
    'from patchcue.sidebar import NEWS_DB_ID, NEWS_SCHEMA_VERSION, Newsroom; ' +
    'source = Path(sys.argv[2]); destination = Path(sys.argv[3]); ' +
    'temporary = destination.with_name(destination.name + ''.tmp''); ' +
    'temporary.unlink(missing_ok=True); ' +
    'backup.backup(source, temporary); ' +
    'Newsroom(temporary); ' +
    'backup.validate(temporary, NEWS_DB_ID, NEWS_SCHEMA_VERSION); ' +
    'os.replace(temporary, destination)';
end;

procedure BackupNewsDatabase;
var
  Source: String;
  Destination: String;
  Python: String;
  Params: String;
  ResultCode: Integer;
begin
  Source := DatabasePath;
  if not FileExists(Source) then
  begin
    Log('Dawnfold: no existing news database; no pre-install backup needed.');
    Exit;
  end;
  Python := PythonExecutable;
  if not FileExists(Python) then
    RaiseException('Dawnfold could not find the bundled Python runtime needed for the pre-install backup. Setup stopped before launching Dawnfold; the existing database was not modified.');
  if not DirExists(BackupDirectory) then
    if not ForceDirectories(BackupDirectory) then
      RaiseException('Dawnfold could not create the pre-install backup directory. Setup stopped before launching Dawnfold; the existing database was not modified.');
  Destination := NewBackupPath;
  Params := '-I -B -c "' + BackupHelperCode + '" "' + ExpandConstant('{app}') + '" "' + Source + '" "' + Destination + '"';
  if not Exec(Python, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    RaiseException('Dawnfold could not start the pre-install backup helper. Setup stopped before launching Dawnfold; the existing database was not modified.');
  if ResultCode <> 0 then
    RaiseException(Format('Dawnfold could not create and validate a restorable pre-install backup (helper exit code %d). Setup stopped before launching Dawnfold; the existing database was not modified.', [ResultCode]));
  if not FileExists(Destination) then
    RaiseException('Dawnfold did not find the validated pre-install backup after the helper finished. Setup stopped before launching Dawnfold; the existing database was not modified.');
  Log('Dawnfold: saved a consistent, migrated, validated pre-install backup at ' + Destination);
end;

function WaitForAppMutex: Boolean;
var
  Attempt: Integer;
begin
  Result := not CheckForMutexes(AppMutexName);
  Attempt := 0;
  while (not Result) and (Attempt < MutexWaitAttempts) do
  begin
    Sleep(MutexWaitStep);
    Attempt := Attempt + 1;
    Result := not CheckForMutexes(AppMutexName);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  NeedsRestart := False;
  if WaitForAppMutex then
    Result := ''
  else
    Result := 'Dawnfold is still running. Close Dawnfold, then run this installer again. Existing data was not changed.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    BackupNewsDatabase;
end;

function NeedsWebView: Boolean;
var
  Version: String;
  Key: String;
begin
  Key := 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := not ((RegQueryStringValue(HKLM32, Key, 'pv', Version) and (Version <> '0.0.0.0')) or
                 (RegQueryStringValue(HKCU, Key, 'pv', Version) and (Version <> '0.0.0.0')));
end;
