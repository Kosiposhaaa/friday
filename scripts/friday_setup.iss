; Inno Setup 6 script for Friday AI Assistant (FridaySetup.exe)

#define MyAppName "Friday"
#define MyAppVersion "0.5.0-beta"
#define MyAppPublisher "Friday AI"
#define MyAppExeName "Friday.exe"

[Setup]
AppId={{7E8B2C4A-4B9E-4D1F-A6F3-5D8A9C2B1E40}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion=0.5.0.0
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Friday
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=FridaySetup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\release_models\friday.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=force
RestartApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "Запускать Friday автоматически при входе в Windows"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Files]
Source: "..\dist\Friday\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\friday-settings.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "..\release_models\friday.ico"; DestDir: "{app}\cache"; DestName: "friday_icon.ico"; Flags: ignoreversion
Source: "..\browser_extension\*"; DestDir: "{app}\browser_extension"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\spicetify_extension\*"; DestDir: "{app}\spicetify_extension"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\.env.example"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\.env.example"; DestDir: "{app}"; DestName: ".env"; Flags: onlyifdoesntexist
Source: "..\release_models\gigaam-v4-rnnt-stream\*"; DestDir: "{app}\models\gigaam-v4-rnnt-stream"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
Source: "..\release_models\vosk-model-small-ru-0.22\*"; DestDir: "{app}\models\vosk-model-small-ru-0.22"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
Source: "..\release_models\voiceprint\*"; DestDir: "{app}\models\voiceprint"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FridayAssistant"; ValueData: """{app}\{#MyAppExeName}"" --minimized"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure KillRunningFriday();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM Friday.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM friday-settings.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  KillRunningFriday();
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  KillRunningFriday();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  AppDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    AppDir := ExpandConstant('{app}');
    DelTree(AppDir + '\cache', True, True, True);
    DelTree(AppDir + '\logs', True, True, True);
    if not UninstallSilent then
    begin
      if MsgBox('Удалить также ваши личные настройки, API-ключи и память Пятницы (.env, data)?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DeleteFile(AppDir + '\.env');
        DelTree(AppDir + '\data', True, True, True);
        DelTree(AppDir + '\skills', True, True, True);
        DelTree(AppDir + '\plugins', True, True, True);
      end;
    end;
    RemoveDir(AppDir);
  end;
end;
