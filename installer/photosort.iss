; Windows installer (Inno Setup). The GitHub build passes /DMyAppVersion=x.y.z
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif

[Setup]
AppId={{7A0C3E52-4B8E-4E43-9F27-2C1C9E1F5A11}
AppName=PhotoSort
AppVersion={#MyAppVersion}
AppPublisher=PhotoSort
DefaultDirName={autopf}\PhotoSort
DefaultGroupName=PhotoSort
OutputDir=..\dist
OutputBaseFilename=PhotoSort-Setup-{#MyAppVersion}
Compression=lzma2/fast
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=yes
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "Put a PhotoSort icon on the desktop"; Flags: checkedonce

[Files]
Source: "..\dist\PhotoSort\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\PhotoSort"; Filename: "{app}\PhotoSort.exe"
Name: "{autodesktop}\PhotoSort"; Filename: "{app}\PhotoSort.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\PhotoSort.exe"; Description: "Open PhotoSort now"; Flags: nowait postinstall skipifsilent
; after an in-app update (silent install), reopen the app automatically
Filename: "{app}\PhotoSort.exe"; Flags: nowait skipifnotsilent
