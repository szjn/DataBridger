#define MyAppName "Data Bridger"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "szjn"
#define MyAppURL "https://github.com/szjn/DataBridger"
#define MyAppExeName "DataBridger.exe"

[Setup]
AppId={{20257FFA-9629-425D-ACAB-5876F1BE62E3}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\DataBridger
DefaultGroupName=Data Bridger
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist\installer
OutputBaseFilename=DataBridger-Setup-{#MyAppVersion}
SetupIconFile=..\ui\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Installer
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}

[Dirs]
Name: "{app}"; Flags: uninsneveruninstall

[Languages]
Name: "chinesesimplified"; MessagesFile: "Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "..\dist\DataBridger\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
Type: files; Name: "{app}\.keep"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Code]
var
  InstallDirPage: TInputDirWizardPage;

function InstallDirNextButtonClick(Sender: TWizardPage): Boolean;
begin
  Result := False;
  if Trim(InstallDirPage.Values[0]) = '' then
  begin
    MsgBox('请输入或选择安装路径。', mbError, MB_OK);
    Exit;
  end;
  WizardForm.DirEdit.Text := InstallDirPage.Values[0];
  Result := True;
end;

procedure InitializeWizard;
begin
  InstallDirPage := CreateInputDirPage(
    wpWelcome,
    '选择安装位置',
    '请选择 Data Bridger 的安装目录。',
    '可以直接输入路径，或点击“浏览”选择文件夹。需要新建文件夹时，点击“新建文件夹”。',
    False,
    'DataBridger'
  );
  InstallDirPage.Add('安装路径：');
  if WizardForm.PrevAppDir <> '' then
    InstallDirPage.Values[0] := WizardForm.PrevAppDir
  else
    InstallDirPage.Values[0] := ExpandConstant('{localappdata}\Programs\DataBridger');
  InstallDirPage.OnNextButtonClick := @InstallDirNextButtonClick;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    ForceDirectories(ExpandConstant('{app}'));
end;

