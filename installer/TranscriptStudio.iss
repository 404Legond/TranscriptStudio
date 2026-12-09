; Inno Setup 6 script for Transcript Studio. Built by build_windows.ps1:
;   ISCC.exe /DAppVersion=<transcriber.__version__> installer\TranscriptStudio.iss
; Per-user install, no admin rights. Packages the PyInstaller onedir folder dist\TranscriptStudio.
#ifndef AppVersion
  #error AppVersion must be passed by build_windows.ps1 (/DAppVersion=..., read from transcriber/__init__.py)
#endif
#define AppName "Transcript Studio"
#define AppExe "TranscriptStudio.exe"

[Setup]
; Stable AppId: never change it, or upgrades/uninstall will treat it as a different app.
AppId={{E55BCAD9-49A5-49E1-AC46-A9E814D5F9A8}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Transcript Studio
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\TranscriptStudio
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir=..\dist
OutputBaseFilename=TranscriptStudio-Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\TranscriptStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Optional: place Microsoft's Evergreen bootstrapper here before building to bundle it.
Source: "MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall dontcopy skipifsourcedoesntexist

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
const
  WV2Key = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WV2Url = 'https://developer.microsoft.com/microsoft-edge/webview2/';

function WebView2Installed(): Boolean;
var v: String;
begin
  Result :=
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', v) and (v <> '') and (v <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM, WV2Key, 'pv', v) and (v <> '') and (v <> '0.0.0.0')) or
    (RegQueryStringValue(HKCU, WV2Key, 'pv', v) and (v <> '') and (v <> '0.0.0.0'));
end;

procedure EnsureWebView2();
var rc: Integer; ok: Boolean;
begin
  if WebView2Installed() then Exit;
  ok := False;
  try
    ExtractTemporaryFile('MicrosoftEdgeWebview2Setup.exe');
    ok := Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '', SW_SHOW, ewWaitUntilTerminated, rc) and (rc = 0);
  except
    ok := False;   { bootstrapper was not bundled in this build }
  end;
  if not ok then
    if MsgBox('Transcript Studio needs the Microsoft Edge WebView2 Runtime, which was not found.' #13#10 +
              'Open Microsoft''s official download page now?', mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', WV2Url, '', '', SW_SHOWNORMAL, ewNoWait, rc);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then EnsureWebView2();
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var data: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    data := ExpandConstant('{localappdata}\TranscriptStudio');
    if DirExists(data) then
      { Default button is No (keep): history and ~640 MB of downloaded tools/model stay unless the user says yes. }
      if SuppressibleMsgBox('Also delete your saved transcripts, settings and downloaded tools?' #13#10 + data,
                            mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        DelTree(data, True, True, True);
  end;
end;
