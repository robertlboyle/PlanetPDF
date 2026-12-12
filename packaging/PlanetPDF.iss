; PlanetPDF installer (Inno Setup 6; packaging, 2026-10-04). Built by scripts\build.ps1,
; which passes /DAppVersion=… /DStage=… /DOutput=…, the voices installer it downloads (/DVoicesFile=…
; /DVoicesSha256=… /DVoicesMB=…, from packaging\voices-installer.json), and, to sign, /DSign /Splanet=….
;
; Layout (core/update.py):  {app}\PlanetPDF.exe       the launcher (native, launcher\: Rust)
;                           {app}\current.txt         the version it starts
;                           {app}\versions\<version>  the program (+ Ghostscript, OCR files)
;                           {app}\models              Read Out Loud voices (optional, shared: their own
;                                                     installer, PlanetPDF-Voices.iss, downloaded when ticked)
; Per machine (admin), Start menu shortcut, "Open with" for .pdf, and a question whether
; PlanetPDF should open PDF files: Windows doesn't let an installer make itself the default,
; so a yes opens Windows' own "How do you want to open .pdf files?" chooser, where the user
; picks PlanetPDF (the chooser since 2026-10-18). Silent install for IT: /VERYSILENT
; /SUPPRESSMSGBOXES (add /COMPONENTS="main,printer,voices" to download and install the voices too).
; The natural reading voices aren't inside this Setup (they would make it far larger):
; ticking them downloads PlanetPDF-Voices-Setup from software.planet.net, checks it against
; the SHA-256 built in here, and runs it silently after PlanetPDF's files are in.

#ifndef AppVersion
  #error Run scripts\build.ps1 (AppVersion not given)
#endif
#ifndef VoicesFile
  #error Run scripts\build.ps1 (the voices installer isn't named: packaging\voices-installer.json)
#endif
#define VoicesUrl "https://software.planet.net/downloads/" + VoicesFile
; (PlanetPDF-Voices.iss's AppId: its entry in Apps goes when PlanetPDF is uninstalled)
#define VoicesUninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{E5E58D41-A0E3-486C-9EA8-D134A62351FD}_is1"

#define AppName "PlanetPDF"
#define Publisher "Planet Networks"
#define ProgId "PlanetPDF.Document"

[Setup]
#ifdef Sign
; Setup and its uninstaller signed with Planet Networks' certificate (scripts\sign.ps1, passed by
; scripts\build.ps1 as the sign tool "planet"). The programs inside are signed
; before they're packed.
SignTool=planet
SignedUninstaller=yes
#endif
AppId={{6F3C2A51-8E4B-4C1D-9A57-2B7D0E9C4F18}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#Publisher}
VersionInfoVersion={#AppVersion}
VersionInfoCompany={#Publisher}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#Output}
OutputBaseFilename=PlanetPDF-Setup-{#AppVersion}
SetupIconFile={#Stage}\app\PlanetPDF.ico
UninstallDisplayIcon={app}\PlanetPDF.exe
UninstallDisplayName={#AppName}
WizardStyle=modern
; PlanetPDF's pictures instead of Inno Setup's own (scripts\make_installer_images.py; Setup picks
; the size for the screen's scaling)
WizardImageFile=images\wizard-164x314.png,images\wizard-192x386.png,images\wizard-246x459.png,images\wizard-273x556.png,images\wizard-328x604.png,images\wizard-355x700.png,images\wizard-410x797.png
WizardSmallImageFile=images\small-55x55.png,images\small-64x68.png,images\small-69x69.png,images\small-83x80.png,images\small-92x97.png,images\small-110x106.png,images\small-119x123.png,images\small-138x140.png
Compression=lzma2/normal
SolidCompression=no
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes
ChangesEnvironment=yes
; every task starts ticked on every install, the desktop shortcut too, not as last time's
; answers
UsePreviousTasks=no

[Types]
; (named anew on 2026-11-27, when the voices left this Setup: an earlier install's "full" / "compact"
;  isn't brought back, so an update never downloads the voices unasked; voices already there stay)
Name: "standard"; Description: "PlanetPDF and the PlanetPDF printer"
Name: "withvoices"; Description: "PlanetPDF, the printer, and the natural reading voices (a {#VoicesMB} MB download)"
Name: "custom"; Description: "Custom"; Flags: iscustom

[Components]
Name: "main"; Description: "PlanetPDF (with OCR and Ghostscript for PDF/A, PDF/X, PDF/E)"; Types: standard withvoices custom; Flags: fixed
Name: "printer"; Description: "The PlanetPDF printer: print from any program to a PDF that opens in PlanetPDF (PlanetPDF asks where to save it)"; Types: standard withvoices
Name: "voices"; Description: "Natural reading voices for Read Out Loud: downloaded during setup ({#VoicesMB} MB; without them PlanetPDF reads with the Windows voices; you can add them later)"; Types: withvoices; ExtraDiskSpaceRequired: 482000000

[Files]
; Setup's own copy of the printer's setup program, used before anything in PlanetPDF's folder is
; run (PrepareToInstall: security review 2026-11-27, finding 3)
Source: "{#Stage}\app\printer\planetpdf-printer-setup.exe"; Flags: dontcopy
; the launcher, at the top
Source: "{#Stage}\app\*"; DestDir: "{app}"; Excludes: "PlanetPDF.ico,printer\*"; Components: main; Flags: ignoreversion recursesubdirs createallsubdirs
; the PlanetPDF printer's service and its setup program (run below)
Source: "{#Stage}\app\printer\*"; DestDir: "{app}\printer"; Components: printer; Check: FolderIsProtected; Flags: ignoreversion
; the program, in its version folder
Source: "{#Stage}\versions\{#AppVersion}\*"; DestDir: "{app}\versions\{#AppVersion}"; Components: main; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; (AppUserModelID = windows_shell.APP_USER_MODEL_ID: the taskbar takes its icon from this shortcut)
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\PlanetPDF.exe"; Comment: "Open, edit, sign and protect PDF files"; AppUserModelID: "PlanetNetworks.PlanetPDF"
; the manual as a PDF (Help ▸ PlanetPDF Help shows the same in the program)
Name: "{autoprograms}\{#AppName} Manual"; Filename: "{app}\PlanetPDF Manual.pdf"; Comment: "The PlanetPDF user manual"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\PlanetPDF.exe"; Tasks: desktopicon; AppUserModelID: "PlanetNetworks.PlanetPDF"

[Tasks]
Name: "defaultpdf"; Description: "Make PlanetPDF the default app for opening PDF files (Windows asks you to confirm)"
Name: "desktopicon"; Description: "Create a desktop shortcut"
Name: "addtopath"; Description: "Let command prompts and scripts run planetpdf (adds PlanetPDF to the PATH)"

[Registry]
; the command line: planetpdf in any command prompt runs {app}\PlanetPDF.com (removed again on uninstall)
Root: HKLM; Subkey: "SYSTEM\CurrentControlSet\Control\Session Manager\Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Tasks: addtopath; Check: NotInPath(ExpandConstant('{app}'))
; "Open with" and Windows' Default apps list for .pdf (each user chooses the default themselves)
Root: HKLM; Subkey: "Software\Classes\{#ProgId}"; ValueType: string; ValueName: ""; ValueData: "PDF Document"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\Classes\{#ProgId}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\PlanetPDF.exe,0"
Root: HKLM; Subkey: "Software\Classes\{#ProgId}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\PlanetPDF.exe"" ""%1"""
Root: HKLM; Subkey: "Software\Classes\.pdf\OpenWithProgids"; ValueType: string; ValueName: "{#ProgId}"; ValueData: ""; Flags: uninsdeletevalue
Root: HKLM; Subkey: "Software\Classes\Applications\PlanetPDF.exe"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\Classes\Applications\PlanetPDF.exe\SupportedTypes"; ValueType: string; ValueName: ".pdf"; ValueData: ""
Root: HKLM; Subkey: "Software\Classes\Applications\PlanetPDF.exe\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\PlanetPDF.exe"" ""%1"""
Root: HKLM; Subkey: "Software\{#Publisher}\{#AppName}\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\{#Publisher}\{#AppName}\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "Open, edit, sign and protect PDF files"
Root: HKLM; Subkey: "Software\{#Publisher}\{#AppName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".pdf"; ValueData: "{#ProgId}"
; where PlanetPDF is (the PlanetPDF Print Service starts the launcher from here)
Root: HKLM; Subkey: "Software\{#Publisher}\{#AppName}"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletevalue
Root: HKLM; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "{#AppName}"; ValueData: "Software\{#Publisher}\{#AppName}\Capabilities"; Flags: uninsdeletevalue

[Run]
; Every entry first points current.txt at this version (SetCurrentVersion): Inno runs these
; entries BEFORE CurStepChanged(ssPostInstall), so the launcher (PlanetPDF.exe) would otherwise start
; the version installed before (installing 0.1.8 once started 0.1.0)
; (the PlanetPDF printer is added in [Code], AddPrinter: its message is shown if it fails)
; Windows' "How do you want to open .pdf files?" chooser (PlanetPDF.exe --choose-pdf-app), as the
; user who ran Setup, not the administrator
Filename: "{app}\PlanetPDF.exe"; Parameters: "--choose-pdf-app"; Tasks: defaultpdf; Flags: nowait runasoriginaluser skipifsilent; StatusMsg: "Asking Windows which app opens PDF files..."; BeforeInstall: SetCurrentVersion
Filename: "{app}\PlanetPDF.exe"; Description: "Start PlanetPDF"; Flags: nowait postinstall skipifsilent runasoriginaluser; BeforeInstall: SetCurrentVersion

[UninstallRun]
; The PlanetPDF printer is removed in [Code] (RemovePrinter), by a private copy of its setup program
; that has the checksum Setup recorded, else with Windows' own tools (security review 2026-12-07,
; finding 1: the uninstaller ran whatever was in the folder). This entry only takes the place of the
; one earlier versions left in the uninstall log under the same RunOnceId, which ran the printer's
; setup program from PlanetPDF's folder: the uninstaller runs one entry per RunOnceId.
Filename: "{sys}\sc.exe"; Parameters: "stop PlanetPDFPrint"; Flags: runhidden waituntilterminated; RunOnceId: "RemovePlanetPDFPrinter"

[InstallDelete]
; the Python launcher's runtime folder (before 2026-10-07; the launcher is now one native exe)
Type: filesandordirs; Name: "{app}\_internal"

[UninstallDelete]
; every version folder (also ones added by updates) and the voices
Type: filesandordirs; Name: "{app}\versions"
Type: filesandordirs; Name: "{app}\models"
Type: files; Name: "{app}\current.txt"
; what the updater's administrator step wrote (update-status: security review 2026-11-21)
Type: filesandordirs; Name: "{app}\update-status"
; the print service's working folder, its log and any printouts it held (review 2026-11-27:
; printer.log was left behind); the folder of its own it made when that one couldn't be used goes in
; [Code] (RemoveSpoolFallback): only the one the service recorded, never every PlanetPDF-Spool-*, which
; any user can make (security review 2026-12-07, finding 5)
Type: filesandordirs; Name: "{commonappdata}\PlanetPDF"
Type: dirifempty; Name: "{app}"

[Code]
const EnvironmentKey = 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment';

{ The taskbar button's icon (it showed a generic program file icon).
  Setup runs its wizard from a temporary "<name>.tmp" copy, and Windows 11's taskbar draws the icon
  of that file, the generic one, although the window itself has PlanetPDF's (its title bar shows it).
  With an app identity of its own, the taskbar uses the window's icon instead. }
function SetCurrentProcessExplicitAppUserModelID(AppID: String): HRESULT;
  external 'SetCurrentProcessExplicitAppUserModelID@shell32.dll stdcall';

function InitializeSetup: Boolean;
begin
  SetCurrentProcessExplicitAppUserModelID('PlanetNetworks.PlanetPDF.Setup');
  Result := True;
end;

function InitializeUninstall: Boolean;
begin
  SetCurrentProcessExplicitAppUserModelID('PlanetNetworks.PlanetPDF.Setup');
  Result := True;
end;

{ Whether Folder is already one of the PATH's entries. }
function NotInPath(Folder: String): Boolean;
var
  Path: String;
begin
  if not RegQueryStringValue(HKEY_LOCAL_MACHINE, EnvironmentKey, 'Path', Path) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Folder) + ';', ';' + Uppercase(Path) + ';') = 0;
end;

const
  ReparsePoint = $400;
  OurKey = 'Software\{#Publisher}\{#AppName}';
  PrinterSetupHash = 'PrinterSetupSha256';  { (core/update.py PRINTER_SETUP_HASH: updates write it too) }
  SpoolPrefix = 'PlanetPDF-Spool-';

{ Whether A and B name the same folder (letter case and a final backslash aside). }
function SamePath(A, B: String): Boolean;
begin
  Result := CompareText(RemoveBackslashUnlessRoot(A), RemoveBackslashUnlessRoot(B)) = 0;
end;

{ Whether the drive Folder is on keeps Windows permissions (NTFS, ReFS: FILE_PERSISTENT_ACLS). On
  exFAT or FAT anyone can change anything, whatever Setup sets (security review 2026-12-07, finding 1:
  there the uninstaller ran a program a user had put in PlanetPDF's folder, as administrator). }
function GetVolumePathName(FileName: String; VolumePathName: String; BufferLength: DWORD): Boolean;
  external 'GetVolumePathNameW@kernel32.dll stdcall';
function GetVolumeInformation(RootPathName: String; VolumeNameBuffer: String; VolumeNameSize: DWORD;
  var VolumeSerialNumber: DWORD; var MaximumComponentLength: DWORD; var FileSystemFlags: DWORD;
  FileSystemNameBuffer: String; FileSystemNameSize: DWORD): Boolean;
  external 'GetVolumeInformationW@kernel32.dll stdcall';

function DriveKeepsPermissions(Folder: String): Boolean;
var
  Buffer, Root, Name, FileSystem: String;
  Serial, MaxLength, Flags: DWORD;
begin
  Buffer := StringOfChar(#0, 1024);
  if GetVolumePathName(Folder, Buffer, 1024) and (Pos(#0, Buffer) > 1) then
    Root := Copy(Buffer, 1, Pos(#0, Buffer) - 1)
  else
    Root := AddBackslash(ExtractFileDrive(Folder));
  Name := StringOfChar(#0, 261);
  FileSystem := StringOfChar(#0, 261);
  Flags := 0;
  Result := GetVolumeInformation(AddBackslash(Root), Name, 261, Serial, MaxLength, Flags, FileSystem, 261)
    and (Flags and $8 <> 0);
  if not Result then
    Log('The drive of ' + Folder + ' (' + Root + ') doesn''t keep Windows permissions.');
end;

{ The PlanetPDF printer, removed without running anything a user could have put in PlanetPDF's
  folder (security review 2026-12-07, finding 1): its setup program runs only as a private copy
  whose SHA-256 is the one Setup (or an update) recorded where only administrators write, and only
  on a drive that keeps permissions; otherwise Windows' own tools remove the service, the printer,
  and its port. }
procedure RemovePrinterWithWindowsTools;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop PlanetPDFPrint', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -Command "Remove-Printer -Name ''PlanetPDF'' -ErrorAction SilentlyContinue; '
    + 'Remove-PrinterPort -Name ''\\.\pipe\PlanetPDF'' -ErrorAction SilentlyContinue"',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete PlanetPDFPrint', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Log('The PlanetPDF printer was removed with Windows'' own tools.');
end;

procedure RemovePrinter;
var
  Helper, Copied, Wanted: String;
  Code: Integer;
begin
  Helper := ExpandConstant('{app}\printer\planetpdf-printer-setup.exe');
  try
    Copied := ExpandConstant('{tmp}\planetpdf-printer-setup.exe');
  except
    Copied := '';
  end;
  if (Copied <> '') and DriveKeepsPermissions(ExpandConstant('{app}')) and FileExists(Helper)
     and RegQueryStringValue(HKEY_LOCAL_MACHINE_64, OurKey, PrinterSetupHash, Wanted) and (Wanted <> '')
     and CopyFile(Helper, Copied, False) then
  begin
    try
      if CompareText(GetSHA256OfFile(Copied), Wanted) = 0 then
      begin
        if Exec(Copied, 'uninstall', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
        begin
          Log('The PlanetPDF printer was removed.');
          exit;
        end;
      end
      else
        Log('The printer setup program in PlanetPDF''s folder isn''t the one installed: not run.');
    except
      Log('The printer setup program couldn''t be checked: ' + GetExceptionMessage);
    end;
  end;
  RemovePrinterWithWindowsTools;
end;

{ The print service's own spool folder, made when ProgramData\PlanetPDF couldn't be used: only the one
  it recorded (as SYSTEM, in HKLM), and only directly in ProgramData with its name (security review
  2026-12-07, finding 5: every PlanetPDF-Spool-* folder went, and any user can make those). A link
  is removed itself, never followed. }
var
  SpoolFallback: String;

procedure RemoveSpoolFallback;
var
  Name: String;
  Find: TFindRec;
begin
  if SpoolFallback = '' then
    exit;
  Name := ExtractFileName(RemoveBackslash(SpoolFallback));
  if not SamePath(ExtractFileDir(RemoveBackslash(SpoolFallback)), ExpandConstant('{commonappdata}'))
     or (CompareText(Copy(Name, 1, Length(SpoolPrefix)), SpoolPrefix) <> 0) or (Length(Name) <= Length(SpoolPrefix))
     or (Pos('..', Name) > 0) or (Pos('/', Name) > 0) then
  begin
    Log('Not removed (not the print service''s own folder): ' + SpoolFallback);
    exit;
  end;
  if not FindFirst(RemoveBackslash(SpoolFallback), Find) then
    exit;
  try
    if Find.Attributes and ReparsePoint <> 0 then
      RemoveDir(RemoveBackslash(SpoolFallback))
    else if Find.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0 then
      DelTree(RemoveBackslash(SpoolFallback), True, True, True);
  finally
    FindClose(Find);
  end;
  Log('Removed the print service''s own spool folder: ' + SpoolFallback);
end;

{ Uninstalling: the PlanetPDF printer first (RemovePrinter); afterwards PlanetPDF's folder out of the
  PATH again, the natural voices' own entry in Apps (their files went with the models folder), the
  print service's own spool folder, and PlanetPDF's registry key (left behind before 1.0.12). }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Path, Folder: String;
  P: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    if not RegQueryStringValue(HKEY_LOCAL_MACHINE_64, OurKey, 'SpoolFallback', SpoolFallback) then
      SpoolFallback := '';
    RemovePrinter;
    exit;
  end;
  if CurUninstallStep <> usPostUninstall then
    exit;
  RemoveSpoolFallback;
  RegDeleteKeyIncludingSubkeys(HKEY_LOCAL_MACHINE_64, OurKey);
  RegDeleteKeyIfEmpty(HKEY_LOCAL_MACHINE_64, 'Software\{#Publisher}');
  RegDeleteKeyIncludingSubkeys(HKEY_LOCAL_MACHINE, '{#VoicesUninstallKey}');
  if not RegQueryStringValue(HKEY_LOCAL_MACHINE, EnvironmentKey, 'Path', Path) then
    exit;
  Folder := ExpandConstant('{app}');
  P := Pos(';' + Uppercase(Folder) + ';', ';' + Uppercase(Path) + ';');
  if P = 0 then
    exit;
  Delete(Path, P - 1, Length(Folder) + 1);
  if (Length(Path) > 0) and (Path[1] = ';') then
    Delete(Path, 1, 1);
  RegWriteExpandStringValue(HKEY_LOCAL_MACHINE, EnvironmentKey, 'Path', Path);
end;

// Only administrators (and Windows itself) may change PlanetPDF's folder; everyone else may read
// and run what is in it (security list 2026-11-26, item 3). In Program Files that is how a new
// folder starts out. Anywhere else (D:\Apps…) a new folder usually inherits the right for every
// user to write, and then any user could put a program of their own in place of PlanetPDF.exe,
// which everyone else runs, or of the print service, which runs with system rights. So Setup
// sets the folder's permissions itself, wherever it is: before the files are copied (ProtectFolder:
// they inherit them), and again over everything in it afterwards (ProtectContents: files left by
// an earlier install, or put there by someone while the folder was open, get the same owner and
// permissions). Windows' own icacls does it, started from System32 by its full path.
//   S-1-5-18 SYSTEM, S-1-5-32-544 Administrators: full; S-1-5-32-545 Users, S-1-15-2-1 app
//   packages: read and run (as in Program Files).
var
  FolderProtected: Boolean;

function Icacls(Parameters: String): Boolean;
var
  Code: Integer;
begin
  Code := -1;
  Result := Exec(ExpandConstant('{sys}\icacls.exe'), Parameters, '', SW_HIDE, ewWaitUntilTerminated, Code)
    and (Code = 0);
  if not Result then
    Log('icacls ' + Parameters + ' failed (exit code ' + IntToStr(Code) + ')');
end;

procedure ProtectFolder;
var
  Folder: String;
begin
  Folder := ExpandConstant('{app}');
  ForceDirectories(Folder);
  // owner: Administrators; then nothing inherited and nothing left over; then exactly these
  FolderProtected := Icacls('"' + Folder + '" /setowner *S-1-5-32-544 /Q')
    and Icacls('"' + Folder + '" /reset /Q')
    and Icacls('"' + Folder + '" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F'
               + ' *S-1-5-32-545:(OI)(CI)RX *S-1-15-2-1:(OI)(CI)RX /Q');
  if FolderProtected then
    Log('PlanetPDF''s folder is closed to everyone but administrators: ' + Folder)
  else
    Log('PlanetPDF''s folder could NOT be closed to other users: ' + Folder);
end;

procedure ProtectContents;
var
  Inside: String;
begin
  if not FolderProtected then
    exit;
  WizardForm.StatusLabel.Caption := 'Protecting PlanetPDF''s folder...';
  WizardForm.StatusLabel.Update;
  Inside := '"' + ExpandConstant('{app}') + '\*"';
  // (/C: go on past a file that can't be changed; the print service's setup checks what matters)
  Icacls(Inside + ' /setowner *S-1-5-32-544 /T /C /Q');
  Icacls(Inside + ' /reset /T /C /Q');
end;

{ Before the copy (security review 2026-12-07, finding 1): everything already inside the folder gets
  Administrators as owner and the folder's permissions, so a subfolder a user owned (printer\, a
  version folder) can't be written during the copy. /L: a link itself, never what it points to. }
procedure TakeOwnershipInside;
var
  Inside: String;
begin
  Inside := '"' + ExpandConstant('{app}') + '\*"';
  Icacls(Inside + ' /setowner *S-1-5-32-544 /T /C /L /Q');
  Icacls(Inside + ' /reset /T /C /L /Q');
end;

function FolderIsProtected: Boolean;
begin
  Result := FolderProtected;
end;

// What Setup doesn't install, taken out of PlanetPDF's folder before its files go in (security
// review 2026-11-27, finding 3: a vcruntime140.dll a user had put in printer\ stayed after the
// install, and the print service, with system rights, loaded it). Links to other places (junctions,
// symbolic links) are never PlanetPDF's: they go wherever they are found here, so nothing that
// closes the folder follows one.
var
  FolderWasOpen: Boolean;  { (before Setup closed it: what was in it may be anyone's) }
  OpenParts: String;

const
  CodeTypes = '|.exe|.com|.dll|.drv|.ocx|.cpl|.sys|.pyd|.bat|.cmd|.ps1|.vbs|.js|.jse|.wsf|.msi|.lnk|.scr|.hta|.manifest|.local|';
  OwnTopFiles = '|planetpdf.exe|planetpdf.com|current.txt|update.json|policy.json|third-party-notices.txt|planetpdf manual.pdf|';
  OwnPrinterFiles = '|planetpdf-print-service.exe|planetpdf-printer-setup.exe|';

procedure RemoveEntry(Path: String; Find: TFindRec);
begin
  if Find.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0 then
  begin
    if Find.Attributes and ReparsePoint <> 0 then
      RemoveDir(Path)  { (the link itself, never what it points to) }
    else
      DelTree(Path, True, True, True);
  end
  else
    DeleteFile(Path);
  Log('Taken out of PlanetPDF''s folder (Setup doesn''t install it): ' + Path);
end;

{ Every entry of Folder that Keep says no to is taken out. }
procedure TidyEntries(Folder: String; Top: Boolean);
var
  Find: TFindRec;
  Name, Lower: String;
  Link, Dir, Ours: Boolean;
begin
  if not FindFirst(Folder + '\*', Find) then
    exit;
  try
    repeat
      Name := Find.Name;
      if (Name = '.') or (Name = '..') then
        continue;
      Lower := Lowercase(Name);
      Link := Find.Attributes and ReparsePoint <> 0;
      Dir := Find.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0;
      if Top then
      begin
        if Dir then
          Ours := not Link and (Pos('.local', Lower) = 0)
        else
          Ours := not Link and ((Pos('|' + Lower + '|', OwnTopFiles) > 0) or (Pos('unins', Lower) = 1)
                                or (Pos('|' + Lowercase(ExtractFileExt(Name)) + '|', CodeTypes) = 0));
      end
      else
        Ours := not Dir and not Link and (Pos('|' + Lower + '|', OwnPrinterFiles) > 0);
      if not Ours then
        RemoveEntry(Folder + '\' + Name, Find);
    until not FindNext(Find);
  finally
    FindClose(Find);
  end;
end;

{ Links to other places anywhere below Folder (not followed). }
procedure RemoveLinks(Folder: String);
var
  Find: TFindRec;
begin
  if not FindFirst(Folder + '\*', Find) then
    exit;
  try
    repeat
      if (Find.Name = '.') or (Find.Name = '..') then
        continue;
      if Find.Attributes and ReparsePoint <> 0 then
        RemoveEntry(Folder + '\' + Find.Name, Find)
      else if Find.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0 then
        RemoveLinks(Folder + '\' + Find.Name);
    until not FindNext(Find);
  finally
    FindClose(Find);
  end;
end;

procedure TidyFolder;
var
  App, Version: String;
begin
  App := ExpandConstant('{app}');
  if not DirExists(App) then
    exit;
  TidyEntries(App, True);
  if DirExists(App + '\printer') then
    TidyEntries(App + '\printer', False);
  RemoveLinks(App);
  { the version being installed is copied into an empty folder (one in use stays: its files are
    replaced, and only administrators could change it, if the folder was closed already) }
  Version := App + '\versions\{#AppVersion}';
  if DirExists(Version) and RenameFile(Version, Version + '.old-setup') then
    DelTree(Version + '.old-setup', True, True, True);
end;

{ Files an administrator put in a folder others could change can't be told apart from anyone
  else's: the settings files that would count are set aside, for an administrator to look at (the
  message comes once the install is done: TellWhatWasOpen). }
var
  SetAside: String;

procedure SetAsideSettings(From: String);
var
  App, Name: String;
  I: Integer;
  Find: TFindRec;
begin
  App := ExpandConstant('{app}');
  for I := 0 to 1 do
  begin
    if I = 0 then Name := 'policy.json' else Name := 'update.json';
    if FileExists(From + '\' + Name) then
    begin
      DeleteFile(App + '\' + Name + '.untrusted');
      if RenameFile(From + '\' + Name, App + '\' + Name + '.untrusted') then
        SetAside := SetAside + '  ' + Name + ' is now ' + Name + '.untrusted' + #13#10;
    end;
  end;
  { (ones set aside by an earlier Setup stay for an administrator to look at) }
  if FindFirst(From + '\*.untrusted', Find) then
  try
    repeat
      if Find.Attributes and (FILE_ATTRIBUTE_DIRECTORY or ReparsePoint) = 0 then
        RenameFile(From + '\' + Find.Name, App + '\' + Find.Name);
    until not FindNext(Find);
  finally
    FindClose(Find);
  end;
end;

{ All or nothing (review 2026-12-11): the whole folder is moved aside in one step, which Windows
  refuses while anything in it is in use. So a file someone holds open stops Setup before anything is
  removed, and the installed PlanetPDF keeps working; before, Setup removed what it could and only
  then found the file it couldn't, leaving no PlanetPDF at all. }
function SetFolderAside(App: String; var Aside: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to 20 do
  begin
    Aside := App + '.setup-' + GetDateTimeString('hhnnsszzz', #0, #0) + '-' + IntToStr(Random(1000000));
    if DirExists(Aside) or FileExists(Aside) then
      continue;
    Result := RenameFile(App, Aside);
    if Result then
      Log('PlanetPDF''s folder was set aside to be removed: ' + Aside)
    else
      Log('PlanetPDF''s folder couldn''t be set aside (something in it is in use): ' + App);
    exit;
  end;
end;

procedure TellWhatWasOpen;
var
  Said: String;
begin
  if not FolderWasOpen then
    exit;
  Said := 'Before this install, other users of this computer could change files in PlanetPDF''s folder:'
    + #13#10 + OpenParts + #13#10 + 'Setup has closed it to everyone but administrators and removed everything '
    + 'that was in it (earlier versions, the printer''s programs, and the natural voices, if they were there), '
    + 'then installed PlanetPDF afresh. If you used the natural reading voices, install them again (PlanetPDF''s '
    + 'Preferences, Read Out Loud).';
  if SetAside <> '' then
    Said := Said + #13#10#13#10 + 'These settings files could have been written by anyone, so PlanetPDF no '
      + 'longer uses them:' + #13#10 + SetAside + #13#10 + 'If they are your own, check them and give them their '
      + 'names back.';
  SuppressibleMsgBox(Said, mbInformation, MB_OK, IDOK);
end;

{ Everything in a folder that others could change before Setup closed it is removed, at every depth
  (security review 2026-12-07, finding 1: a version folder, printer\, or the uninstaller's own files
  someone had put there were kept, given to Administrators, and run as administrator). Only the
  settings files set aside stay. Returns what couldn't be removed ('' = it is empty). }
function EmptyFolder(App: String): String;
var
  Find: TFindRec;
  Pass: Integer;
begin
  Result := '';
  for Pass := 1 to 2 do
  begin
    if not FindFirst(App + '\*', Find) then
      exit;
    try
      repeat
        if (Find.Name = '.') or (Find.Name = '..') then
          continue;
        if (Find.Attributes and (FILE_ATTRIBUTE_DIRECTORY or ReparsePoint) = 0)
           and (CompareText(ExtractFileExt(Find.Name), '.untrusted') = 0) then
          continue;
        if Pass = 1 then
          RemoveEntry(App + '\' + Find.Name, Find)
        else
          Result := Result + '  ' + App + '\' + Find.Name + #13#10;
      until not FindNext(Find);
    finally
      FindClose(Find);
    end;
  end;
end;

{ Finding 2 of the same review: Setup into a folder holding other software (C:\Apps) took out that
  software's programs and changed the folder's permissions. A folder that isn't empty is used only
  when it is PlanetPDF's: the one PlanetPDF's installer registered (only administrators write
  there). }
function FolderIsEmpty(Folder: String): Boolean;
var
  Find: TFindRec;
begin
  Result := True;
  if not FindFirst(Folder + '\*', Find) then
    exit;
  try
    repeat
      if (Find.Name <> '.') and (Find.Name <> '..') then
      begin
        Result := False;
        exit;
      end;
    until not FindNext(Find);
  finally
    FindClose(Find);
  end;
end;

function IsPlanetPDFFolder(Folder: String): Boolean;
var
  Registered: String;
begin
  Folder := RemoveBackslashUnlessRoot(Folder);
  Result := not DirExists(Folder) or FolderIsEmpty(Folder);
  if Result then
    exit;
  if RegQueryStringValue(HKEY_LOCAL_MACHINE_64, OurKey, 'InstallDir', Registered) and SamePath(Registered, Folder) then
    Result := True
  else if RegQueryStringValue(HKEY_LOCAL_MACHINE_64,
            'Software\Microsoft\Windows\CurrentVersion\Uninstall\{6F3C2A51-8E4B-4C1D-9A57-2B7D0E9C4F18}_is1',
            'Inno Setup: App Path', Registered) and SamePath(Registered, Folder) then
    Result := True
  else
    { (never by what is in it: an empty PlanetPDF.exe and current.txt, which anyone can make, made a
      folder of other software "PlanetPDF's", and Setup emptied it; review 2026-12-11, finding 6) }
    Result := False;
end;

function NotPlanetPDFMessage(Folder: String): String;
begin
  Result := Folder + ' already holds other files, and it isn''t a PlanetPDF folder. Setup won''t install '
    + 'there: it would change that folder''s permissions and take out programs that aren''t PlanetPDF''s.'
    + #13#10#13#10 + 'Choose an empty folder or a new one, such as ' + AddBackslash(Folder) + '{#AppName}.';
end;

function NoPermissionsMessage(Folder: String): String;
begin
  Result := 'The drive of ' + Folder + ' doesn''t keep Windows permissions (exFAT or FAT), so anyone could '
    + 'replace PlanetPDF''s programs there, which other users and administrators run. Install PlanetPDF on '
    + 'a drive that keeps permissions (NTFS), such as in Program Files.';
end;

// Before anything is copied (security reviews 2026-11-27, finding 3, and 2026-12-07, findings 1 and 2):
//   1. a folder that holds other software, or a drive without Windows permissions, is refused;
//   2. Setup's own copy of the printer setup program (from Setup's protected temporary folder) says
//      whether anyone but administrators could change anything in the folder (FolderWasOpen);
//   3. the folder is closed (ProtectFolder), or Setup stops;
//   4. the PlanetPDF Print Service is stopped, by that same copy (never one in the folder); when the
//      folder was open, or the printer isn't being installed (/COMPONENTS="main"), the service is
//      removed too, so none stays registered with a program in the folder;
//   5. links are removed and everything inside is given to Administrators with the folder's
//      permissions, BEFORE the copy (not after: what someone left there would look like Setup's);
//   6. a folder that was open is emptied at every depth, or Setup stops; otherwise what Setup doesn't
//      install is taken out (TidyFolder).
function OwnHelper: String;
begin
  ExtractTemporaryFile('planetpdf-printer-setup.exe');
  Result := ExpandConstant('{tmp}\planetpdf-printer-setup.exe');
end;

{ Review 2026-12-11, finding 5: Setup closed PlanetPDF's folder, but a user who could rename a folder
  above it (C:\Apps, made at the root of C: where users may make folders) put a folder of their own
  in its place, and the print service ran their program as SYSTEM. A folder whose parents others can
  rename or remove, or take it out of, is refused. Returns the message ('' = the folders above are
  administrators' only). }
function ParentsOpenMessage(Folder: String): String;
var
  Code, I: Integer;
  Output: TExecOutput;
  Lines: String;
begin
  Result := '';
  if ExecAndCaptureOutput(OwnHelper, 'check-parents "' + RemoveBackslashUnlessRoot(Folder) + '"', '', SW_HIDE,
                          ewWaitUntilTerminated, Code, Output) and (Code = 0) then
    exit;
  for I := 0 to GetArrayLength(Output.StdErr) - 1 do
    if I < 5 then
      Lines := Lines + '  ' + Output.StdErr[I] + #13#10;
  Result := 'Setup won''t install PlanetPDF in ' + Folder + ': other users of this computer can move a folder '
    + 'above it, and could then put a folder of their own in its place, whose programs other users and the '
    + 'PlanetPDF printer''s service (with system rights) would run:' + #13#10 + Lines + #13#10
    + 'Install PlanetPDF in Program Files, or in a folder whose parent folders only administrators can change.';
  Log(Result);
end;

{ The PlanetPDF printer and its service removed by Setup's own helper; the helper starts the Print
  Spooler for it if it was stopped (review 2026-12-11: with the spooler stopped, the service went
  but the printer stayed, pointing at a pipe nothing of PlanetPDF's held). What went wrong is said
  once the install is done (TellPrinterLeft). }
var
  PrinterLeft: String;

procedure RemovePrinterBeforeInstall;
var
  Code, I: Integer;
  Output: TExecOutput;
begin
  if not ExecAndCaptureOutput(OwnHelper, 'uninstall', '', SW_HIDE, ewWaitUntilTerminated, Code, Output) then
    Code := -1;
  Log('The PlanetPDF printer was removed before the install (exit code ' + IntToStr(Code) + ').');
  if Code <> 0 then
  begin
    PrinterLeft := '';
    for I := 0 to GetArrayLength(Output.StdErr) - 1 do
      PrinterLeft := PrinterLeft + Output.StdErr[I] + #13#10;
    if PrinterLeft = '' then
      PrinterLeft := 'The PlanetPDF printer couldn''t be removed (exit code ' + IntToStr(Code) + ').';
    Log(PrinterLeft);
  end;
end;

procedure TellPrinterLeft;
begin
  if (PrinterLeft <> '') and not WizardIsComponentSelected('printer') then
    SuppressibleMsgBox(PrinterLeft, mbError, MB_OK, IDOK);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code, I: Integer;
  Output: TExecOutput;
  App, Left, Aside: String;
  Existed: Boolean;
begin
  Result := '';
  App := ExpandConstant('{app}');
  if not IsPlanetPDFFolder(App) then
  begin
    Result := NotPlanetPDFMessage(App);
    exit;
  end;
  if not DriveKeepsPermissions(App) then
  begin
    Result := NoPermissionsMessage(App);
    exit;
  end;
  Result := ParentsOpenMessage(App);
  if Result <> '' then
    exit;
  Existed := DirExists(App);
  if Existed then
  begin
    FolderWasOpen := not ExecAndCaptureOutput(OwnHelper, 'check-folder "' + App + '"', '',
                                              SW_HIDE, ewWaitUntilTerminated, Code, Output) or (Code <> 0);
    if FolderWasOpen then
    begin
      for I := 0 to GetArrayLength(Output.StdErr) - 1 do
        if I < 5 then
          OpenParts := OpenParts + Output.StdErr[I] + #13#10;
      Log('PlanetPDF''s folder could be changed by other users before Setup:' + #13#10 + OpenParts);
    end;
  end;
  ProtectFolder;
  if not FolderProtected then
  begin
    if not Existed then
      RemoveDir(App);
    Result := 'Setup couldn''t close ' + App + ' to other users of this computer, so it didn''t install '
      + 'PlanetPDF there: anyone who can write to that folder could replace its programs. Install PlanetPDF '
      + 'on a drive that keeps Windows permissions (NTFS), such as in Program Files.';
    exit;
  end;
  Exec(OwnHelper, 'stop', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if not WizardIsComponentSelected('printer') then
    RemovePrinterBeforeInstall;
  if not Existed then
    exit;
  RemoveLinks(App);
  TakeOwnershipInside;
  RemoveLinks(App);  { (again: nobody else can make one now) }
  if FolderWasOpen then
  begin
    if not SetFolderAside(App, Aside) then
    begin
      Result := 'Other users of this computer could change files in ' + App + ' before this install, so Setup '
        + 'has to remove everything in it first, and some of it is in use. Nothing was removed, and PlanetPDF '
        + 'wasn''t installed. (The PlanetPDF printer is off until it is.)' + #13#10#13#10 + 'Close PlanetPDF '
        + 'for every user, and any window that shows a PlanetPDF message, or restart the computer; then run '
        + 'Setup again.';
      exit;
    end;
    if WizardIsComponentSelected('printer') then
      RemovePrinterBeforeInstall;  { (its service ran a program from the folder that was open) }
    ForceDirectories(App);
    ProtectFolder;
    if not FolderProtected then
    begin
      Result := 'Setup couldn''t close ' + App + ' to other users of this computer, so it didn''t install '
        + 'PlanetPDF there. Run Setup again.';
      exit;
    end;
    SetAsideSettings(Aside);
    Left := EmptyFolder(Aside);
    if Left = '' then
      RemoveDir(Aside)
    else
      Log('Left in ' + Aside + ' (only administrators can change it; remove it by hand):' + #13#10 + Left);
    { (the natural voices went with the folder: their entry in Apps goes too) }
    RegDeleteKeyIncludingSubkeys(HKEY_LOCAL_MACHINE, '{#VoicesUninstallKey}');
    Log('PlanetPDF''s folder was open to other users: everything in it was removed before the install.');
  end
  else
  begin
    TidyFolder;
    if not WizardIsComponentSelected('printer') and DirExists(App + '\printer') then
      DelTree(App + '\printer', True, True, True);
  end;
end;

{ After a yes to "Make PlanetPDF the default app", say what Windows will ask. }
function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo,
  MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo + NewLine + NewLine + MemoTypeInfo + NewLine + NewLine + MemoComponentsInfo;
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
  if WizardIsTaskSelected('defaultpdf') then
    Result := Result + NewLine + NewLine + 'After installing, Windows asks how you want to open PDF files:'
      + NewLine + Space + 'choose PlanetPDF (and Always, if Windows offers it).';
end;

{ Older version folders nobody is running any more go (a running one can't be renamed:
  it's left, and removed by a later update or install). }
procedure RemoveOldVersions;
var
  Find: TFindRec;
  Folder, Name: String;
begin
  Folder := ExpandConstant('{app}\versions\');
  if FindFirst(Folder + '*', Find) then
  try
    repeat
      Name := Find.Name;
      if (Find.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and (Name <> '.') and (Name <> '..')
         and (Name <> '{#AppVersion}') then
      begin
        if RenameFile(Folder + Name, Folder + Name + '.old') or (Pos('.old', Name) > 0) then
        begin
          if Pos('.old', Name) > 0 then
            DelTree(Folder + Name, True, True, True)
          else
            DelTree(Folder + Name + '.old', True, True, True);
        end;
      end;
    until not FindNext(Find);
  finally
    FindClose(Find);
  end;
end;

// "Did you know?" tips on the Installing page (tips, tricks, and features while the files are
// installed): a new one every TipSeconds while files are copied,
// or at once with "Next tip".
const TipSeconds = 9;

var
  Tips: array of String;
  CurrentTip: Integer;
  TipShownAt: DWORD;
  TipHeading, TipText, TipCounter, TipNext: TNewStaticText;

function GetTickCount: DWORD; external 'GetTickCount@kernel32.dll stdcall';

procedure AddTip(Text: String);
begin
  SetArrayLength(Tips, GetArrayLength(Tips) + 1);
  Tips[GetArrayLength(Tips) - 1] := Text;
end;

procedure ShowTip(Index: Integer);
begin
  CurrentTip := Index mod GetArrayLength(Tips);
  TipText.Caption := Tips[CurrentTip];
  TipCounter.Caption := Format('Tip %d of %d', [CurrentTip + 1, GetArrayLength(Tips)]);
  TipShownAt := GetTickCount;
end;

procedure NextTipClick(Sender: TObject);
begin
  ShowTip(CurrentTip + 1);
end;

{ The natural reading voices: downloaded once the Ready page is passed, when ticked and not already
  in PlanetPDF's folder (an earlier install's stay), checked against the SHA-256 built in here,
  then installed silently after PlanetPDF's own files (their Setup needs PlanetPDF's folder). A
  failed download never stops PlanetPDF's install. }
var
  VoicesPage: TDownloadWizardPage;
  VoicesDownloaded: Boolean;

function VoicesThere: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\models\kokoro\kokoro-v1.0.onnx'));
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    { (said here so another folder can be chosen; PrepareToInstall says it again for silent installs) }
    if not IsPlanetPDFFolder(WizardDirValue) then
    begin
      SuppressibleMsgBox(NotPlanetPDFMessage(WizardDirValue), mbError, MB_OK, IDOK);
      Result := False;
    end
    else if not DriveKeepsPermissions(WizardDirValue) then
    begin
      SuppressibleMsgBox(NoPermissionsMessage(WizardDirValue), mbError, MB_OK, IDOK);
      Result := False;
    end
    else if ParentsOpenMessage(WizardDirValue) <> '' then
    begin
      SuppressibleMsgBox(ParentsOpenMessage(WizardDirValue), mbError, MB_OK, IDOK);
      Result := False;
    end;
    exit;
  end;
  if (CurPageID <> wpReady) or not WizardIsComponentSelected('voices') or VoicesThere then
    exit;
  VoicesPage.Clear;
  VoicesPage.Add('{#VoicesUrl}', '{#VoicesFile}', '{#VoicesSha256}');
  VoicesPage.Show;
  try
    try
      VoicesPage.Download;
      VoicesDownloaded := True;
    except
      if VoicesPage.AbortedByUser then
        Log('The voices download was canceled; PlanetPDF is installed without them.')
      else
        SuppressibleMsgBox('The natural reading voices couldn''t be downloaded:' + #13#10 + GetExceptionMessage + #13#10#13#10
          + 'PlanetPDF is installed without them and reads with the Windows voices. To add them later, '
          + 'choose Install Natural Voices in PlanetPDF''s Preferences (Read Out Loud), or run '
          + 'PlanetPDF-Voices-Setup.exe from software.planet.net.', mbError, MB_OK, IDOK);
    end;
  finally
    VoicesPage.Hide;
  end;
end;

procedure InstallVoices;
var
  ResultCode: Integer;
begin
  WizardForm.StatusLabel.Caption := 'Installing the natural reading voices...';
  WizardForm.FilenameLabel.Caption := '';
  if Exec(ExpandConstant('{tmp}\{#VoicesFile}'), '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE,
          ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) then
    Log('The natural reading voices are installed.')
  else
    SuppressibleMsgBox('The natural reading voices were downloaded but couldn''t be installed (code '
      + IntToStr(ResultCode) + '). PlanetPDF is installed and reads with the Windows voices. To add the '
      + 'voices later, run PlanetPDF-Voices-Setup.exe from software.planet.net.', mbError, MB_OK, IDOK);
end;

procedure InitializeWizard;
var
  Page: TNewNotebookPage;
  Gauge: TNewProgressBar;
begin
  VoicesPage := CreateDownloadPage('Downloading the natural reading voices',
    'Setup is downloading PlanetPDF''s natural reading voices ({#VoicesMB} MB). PlanetPDF itself is installed next.', nil);
  AddTip('Press F1 in PlanetPDF for the full user manual, with contents, an index and search.');
  AddTip('Open several PDFs at once: each gets its own tab. Drag a tab out of the window to give that document a window of its own.');
  AddTip('Fill & Sign: draw, type or import your signature once, then place it on any document with one click.');
  AddTip('Redact removes text for good instead of just covering it. Mark words, Social Security numbers, phone numbers or whole areas, then Apply: PlanetPDF checks the result before you share it.');
  AddTip('Scan & OCR ▸ Recognize Text turns scanned pages into text you can search, select and copy.');
  AddTip('Optimize Scans straightens, cleans and shrinks scanned pages, and Compress PDF makes large files much smaller.');
  AddTip('Edit PDF: click a line of text to select it, then click it again to change the words. Drag it to move it, even onto another page.');
  AddTip('Prepare Form finds the blanks on a page (lines, boxes, "Name:" labels) and turns them into fields people can fill in.');
  AddTip('Drag pages from the Pages panel into another document''s window to copy them there.');
  AddTip('Compare shows what changed between two versions of a document, word by word.');
  AddTip('Comment: highlight words and type a note. Others can reply under it, just as in Acrobat.');
  AddTip('View ▸ Read Out Loud reads the page to you in a natural voice.');
  AddTip('Print from any program to the PlanetPDF printer to make a PDF that opens straight in PlanetPDF.');
  AddTip('The keyboard shortcuts are Adobe Acrobat''s, so the ones you know already work. Help ▸ Keyboard Shortcuts lists them all.');
  AddTip('Everything PlanetPDF does can be scripted: type "planetpdf help" in a command prompt to see the commands.');

  Page := WizardForm.InstallingPage;
  Gauge := WizardForm.ProgressGauge;

  TipHeading := TNewStaticText.Create(WizardForm);
  TipHeading.Parent := Page;
  TipHeading.Left := Gauge.Left;
  TipHeading.Top := Gauge.Top + Gauge.Height + ScaleY(28);
  TipHeading.Caption := 'Did you know?';
  TipHeading.Font.Style := [fsBold];

  TipText := TNewStaticText.Create(WizardForm);
  TipText.Parent := Page;
  TipText.ShowAccelChar := False;  { ("Fill & Sign", "Scan & OCR": an "&" is text, not a shortcut mark) }
  TipText.Left := Gauge.Left;
  TipText.Top := TipHeading.Top + TipHeading.Height + ScaleY(6);
  TipText.AutoSize := False;
  TipText.WordWrap := True;
  TipText.Width := Gauge.Width;
  TipText.Height := ScaleY(64);

  TipCounter := TNewStaticText.Create(WizardForm);
  TipCounter.Parent := Page;
  TipCounter.Left := Gauge.Left;
  TipCounter.Top := TipText.Top + TipText.Height + ScaleY(4);
  TipCounter.Font.Color := clGray;

  TipNext := TNewStaticText.Create(WizardForm);
  TipNext.Parent := Page;
  TipNext.Caption := 'Next tip ›';
  TipNext.Font.Color := clBlue;
  TipNext.Font.Style := [fsUnderline];
  TipNext.Cursor := crHand;
  TipNext.OnClick := @NextTipClick;
  TipNext.Top := TipCounter.Top;
  TipNext.Left := Gauge.Left + Gauge.Width - TipNext.Width;

  ShowTip(0);
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  if GetTickCount - TipShownAt >= TipSeconds * 1000 then
    ShowTip(CurrentTip + 1);
end;

{ The launcher starts the version current.txt names: this one, from the moment its files are in. }
var
  ContentsProtected: Boolean;

procedure SetCurrentVersion;
begin
  SaveStringToFile(ExpandConstant('{app}\current.txt'), '{#AppVersion}' + #13#10, False);
  { (the first thing after the files are in, before anything of PlanetPDF's is started) }
  if not ContentsProtected then
  begin
    ContentsProtected := True;
    ProtectContents;
  end;
end;

// The PlanetPDF printer (the PlanetPDF Print Service, its pipe port, the printer): only where
// PlanetPDF's folder is closed to other users, since its service runs with system rights. If it
// can't be added (another program holds its pipe: security review 2026-11-27, finding 4), Setup says
// why and ends with exit code 10, so a silent install shows it too.
var
  PrinterFailed: Boolean;

procedure AddPrinter;
var
  Code, I: Integer;
  Output: TExecOutput;
  Why: String;
begin
  if not WizardIsComponentSelected('printer') or not FolderProtected then
    exit;
  WizardForm.StatusLabel.Caption := 'Adding the PlanetPDF printer...';
  WizardForm.StatusLabel.Update;
  if ExecAndCaptureOutput(ExpandConstant('{app}\printer\planetpdf-printer-setup.exe'), 'install', '', SW_HIDE,
                          ewWaitUntilTerminated, Code, Output) and (Code = 0) then
  begin
    Log('The PlanetPDF printer is ready.');
    exit;
  end;
  PrinterFailed := True;
  Why := '';
  for I := 0 to GetArrayLength(Output.StdErr) - 1 do
    Why := Why + Output.StdErr[I] + #13#10;
  Log('The PlanetPDF printer wasn''t added (exit code ' + IntToStr(Code) + '): ' + Why);
  SuppressibleMsgBox('PlanetPDF is installed, but the PlanetPDF printer wasn''t added:' + #13#10#13#10 + Why,
    mbError, MB_OK, IDOK);
end;

{ The checksum of the printer's setup program, where only administrators write: the uninstaller runs
  a copy of it only when the copy has it (RemovePrinter). Taken from Setup's own copy. }
procedure RecordPrinterSetup;
begin
  if not WizardIsComponentSelected('printer') or not FolderProtected then
  begin
    RegDeleteValue(HKEY_LOCAL_MACHINE_64, OurKey, PrinterSetupHash);
    exit;
  end;
  try
    RegWriteStringValue(HKEY_LOCAL_MACHINE_64, OurKey, PrinterSetupHash, GetSHA256OfFile(OwnHelper));
  except
    Log('The printer setup program''s checksum couldn''t be recorded: ' + GetExceptionMessage);
  end;
end;

function GetCustomSetupExitCode: Integer;
begin
  if PrinterFailed then
    Result := 10
  else
    Result := 0;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    ShowTip(0);
    if not FolderProtected then
      ProtectFolder;  { (PrepareToInstall closed it; again here if that didn't run) }
  end;
  if CurStep = ssPostInstall then
  begin
    SetCurrentVersion;  { (again: with no [Run] entry chosen, this is the first time) }
    AddPrinter;
    RecordPrinterSetup;
    TellWhatWasOpen;
    TellPrinterLeft;
    RemoveOldVersions;
    if VoicesDownloaded then
      InstallVoices;
    if not FolderProtected then
      SuppressibleMsgBox('Setup couldn''t close PlanetPDF''s folder to other users of this computer:' + #13#10
        + ExpandConstant('{app}') + #13#10#13#10
        + 'PlanetPDF is installed and works, but anyone who can write to that folder could replace its programs. '
        + 'The PlanetPDF printer wasn''t added, because its service runs with system rights.' + #13#10#13#10
        + 'Install PlanetPDF on a drive that keeps Windows permissions (NTFS), such as in Program Files, '
        + 'and run Setup again.', mbError, MB_OK, IDOK);
  end;
end;
