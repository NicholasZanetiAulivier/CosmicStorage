; CosmicStorage setup wizard (Inno Setup 6). Built by .github/workflows/build-windows.yml:
;   ISCC /DAppVersion=1.2.3 /DSourceDir=dist\CosmicStorage /DOutputName=CosmicStorage-1.2.3-win64-setup ^
;        /DIconFile=build\icon.ico installer\CosmicStorage.iss
;
; INSTALL LOCATION
;   The wizard installs for all users into C:\Program Files\CosmicStorage (it asks for admin rights).
;   Program Files is read-only for normal users, so the app keeps config.ini, db.sqlite3, bin\ and botapi\
;   in %LocalAppData%\CosmicStorage instead (src/core/paths.py dataDir()).
;
; KEEPING USER DATA
;   The user's data is not part of this package, and the uninstaller only removes what the installer put in
;   {app}, so upgrades and uninstalls leave %LocalAppData%\CosmicStorage alone. The Excludes below make sure a
;   stray copy in the build folder can never be shipped.
;
; NEVER change AppId: it is what lets a new setup upgrade an older install in place.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\CosmicStorage"
#endif
#ifndef OutputName
  #define OutputName "CosmicStorage-" + AppVersion + "-win64-setup"
#endif

[Setup]
AppId={{05B26BE0-559F-46FD-8CB1-7647EA2EDB14}
AppName=CosmicStorage
AppVersion={#AppVersion}
AppPublisher=CosmicStorage
DefaultDirName={autopf}\CosmicStorage
DefaultGroupName=CosmicStorage
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..
OutputBaseFilename={#OutputName}
#ifdef IconFile
SetupIconFile={#IconFile}
#endif
UninstallDisplayIcon={app}\CosmicStorage.exe
UninstallDisplayName=CosmicStorage
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; \
  Excludes: "config.ini,db.sqlite3,db.sqlite3.v1.bak,botapi\*"; \
  Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\CosmicStorage"; Filename: "{app}\CosmicStorage.exe"
Name: "{autodesktop}\CosmicStorage"; Filename: "{app}\CosmicStorage.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\CosmicStorage.exe"; Description: "{cm:LaunchProgram,CosmicStorage}"; \
  Flags: nowait postinstall skipifsilent
