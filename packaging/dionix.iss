; Inno Setup script for Windows installer (dionix-setup.exe).
; Installs dionix.exe (CLI) + dionix-gui.exe (GUI), updates PATH, adds Start Menu shortcut.

#define AppName "Dionix"
#define AppVersion "0.2.0"
#define AppExe "dionix-gui.exe"

[Setup]
AppId={{D8E21B74-9A11-4F2B-A31B-6D2F90C11E01}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Dionix
DefaultGroupName={#AppName}
OutputDir=..\dist
OutputBaseFilename=dionix-setup
Compression=lzma2
SolidCompression=yes
ChangesEnvironment=yes
PrivilegesRequired=lowest

[Files]
Source: "..\dist\dionix\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "Create a Desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "addpath"; Description: "Add dionix CLI to PATH"; GroupDescription: "CLI:"; Flags: checkedonce

[Icons]
Name: "{group}\Dionix"; Filename: "{app}\{#AppExe}"
Name: "{group}\Uninstall Dionix"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Dionix"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; \
  ValueData: "{olddata};{app}"; Tasks: addpath; \
  Check: "NeedsAddPath(ExpandConstant('{app}'))"

[Code]
function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Param) + ';', ';' + Uppercase(OrigPath) + ';') = 0;
end;
