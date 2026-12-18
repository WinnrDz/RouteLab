#define AppName "RouteLab"
#define AppPublisher "RouteLab"
#define AppExeName "RouteLab.exe"
#ifndef AppVersion
  #define AppVersion "0.4.0"
#endif
#ifndef OpenVpnMsi
  #error OpenVpnMsi is not defined. Run build_windows.ps1.
#endif
#ifndef OpenVpnSource
  #error OpenVpnSource is not defined. Run build_windows.ps1.
#endif

[Setup]
AppId={{BDF39B55-6B64-4C86-9D61-3CFA98A01D62}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\RouteLab
DefaultGroupName=RouteLab
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=RouteLab-Setup-x64
ArchitecturesInstallIn64BitMode=x64
ArchitecturesAllowed=x64
PrivilegesRequired=admin
WizardStyle=modern
Compression=lzma2/ultra64
SolidCompression=yes
UninstallDisplayIcon={app}\RouteLab.exe
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\RouteLab.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#OpenVpnMsi}"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "{#OpenVpnSource}"; DestDir: "{app}\licenses\source"; Flags: ignoreversion
Source: "..\licenses\GPL-2.0.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\licenses\THIRD_PARTY_NOTICES.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\RouteLab"; Filename: "{app}\RouteLab.exe"
Name: "{autodesktop}\RouteLab"; Filename: "{app}\RouteLab.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\RouteLab.exe"; Description: "Launch RouteLab"; Flags: postinstall nowait skipifsilent

[Code]
function InitializeSetup(): Boolean;
var
  Version: TWindowsVersion;
begin
  GetWindowsVersionEx(Version);
  if Version.Major < 10 then
  begin
    MsgBox('RouteLab requires Windows 10 or later.', mbError, MB_OK);
    Result := False;
    exit;
  end;
  Result := True;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  MsiPath: String;
  Params: String;
begin
  if CurStep = ssPostInstall then
  begin
    MsiPath := ExpandConstant('{tmp}\OpenVPN-2.7.10-I001-amd64.msi');
    Params := '/i "' + MsiPath + '" ADDLOCAL=OpenVPN,Drivers,Drivers.TAPWindows6,OpenSSL /qn /norestart AUTOSTART=no';
    WizardForm.StatusLabel.Caption := 'Installing RouteLab VPN engine and signed Windows network driver...';
    if not Exec(ExpandConstant('{sys}\msiexec.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      RaiseException('Could not start the bundled VPN engine installer. Windows error: ' + IntToStr(ResultCode));
    if (ResultCode <> 0) and (ResultCode <> 3010) then
      RaiseException('The bundled VPN engine installation failed (MSI exit code ' + IntToStr(ResultCode) + '). RouteLab cannot connect without its network driver.');
  end;
end;
