; Inno Setup script for the Windows installer (Nexus-<version>-Windows-<arch>-Setup.exe).
; Built by .github/workflows/release.yml, roughly:
;   ISCC /DAppVersion=1.2.3 /DArch=arm64 /DSourceExe=C:\path\Nexus.exe /DOutputBase=Nexus-v1.2.3-Windows-ARM64-Setup installer\Nexus.iss
;
; Installs for the current user only (no admin prompt) into %LOCALAPPDATA%\Programs\Nexus, the
; same place build.bat uses, with a Start Menu shortcut and an entry in Settings > Apps to
; uninstall. Running a newer installer updates in place. The vault (in %APPDATA%\Nexus) is
; never touched, by installing or uninstalling.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Arch
  #define Arch "x64"
#endif
#ifndef SourceExe
  #define SourceExe "..\dist\Nexus.exe"
#endif
#ifndef OutputBase
  #define OutputBase "Nexus-Setup"
#endif

[Setup]
; never change AppId: it's how a newer installer finds and updates the installed copy
AppId={{74B0D162-1301-47FD-95DD-2D303C4E93F5}
AppName=Nexus
AppVersion={#AppVersion}
AppVerName=Nexus {#AppVersion}
AppPublisher=Nexus
AppPublisherURL=https://github.com/zallen971/Nexus
AppSupportURL=https://github.com/zallen971/Nexus
AppUpdatesURL=https://github.com/zallen971/Nexus/releases
PrivilegesRequired=lowest
DefaultDirName={autopf}\Nexus
DisableDirPage=auto
DisableProgramGroupPage=yes
DefaultGroupName=Nexus
OutputDir=..\out
OutputBaseFilename={#OutputBase}
SetupIconFile=..\icon.ico
UninstallDisplayIcon={app}\Nexus.exe
UninstallDisplayName=Nexus
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; close a running Nexus before replacing it (an update while it's open)
CloseApplications=yes
RestartApplications=no
; Windows 10 1809 or newer (local terminals use ConPTY)
MinVersion=10.0.17763
#if Arch == "arm64"
ArchitecturesAllowed=arm64
ArchitecturesInstallIn64BitMode=arm64
#else
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceExe}"; DestDir: "{app}"; DestName: "Nexus.exe"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Nexus"; Filename: "{app}\Nexus.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Nexus"; Filename: "{app}\Nexus.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[InstallDelete]
; the program from before it was renamed (RemoteVault); its vault is elsewhere and stays
Type: files; Name: "{localappdata}\Programs\RemoteVault\RemoteVault.exe"
Type: dirifempty; Name: "{localappdata}\Programs\RemoteVault"
Type: files; Name: "{autoprograms}\RemoteVault.lnk"

[Run]
Filename: "{app}\Nexus.exe"; Description: "{cm:LaunchProgram,Nexus}"; Flags: nowait postinstall skipifsilent
