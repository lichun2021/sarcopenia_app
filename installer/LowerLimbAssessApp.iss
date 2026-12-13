; 双下肢功能动作评估系统 V2.0 — 正式交付 Inno Setup 6 安装脚本
; 特性：
;   1. 目录版（onedir）解压一次到位，日常启动秒开且极低杀毒软件误报
;   2. 通过 .installed_mode 标记实现“程序目录与受试者数据目录严格分离”
;      （程序在 {autopf}\LowerLimbAssessApp，数据库与报告在 %LOCALAPPDATA%\LowerLimbAssessApp）
;   3. 支持管理员全局安装与医院受限账户当前用户免管理员安装
;   4. 内置单实例互斥锁检测 + 自动关闭/升级后重启，与内置在线更新器无缝衔接

#ifndef MyAppVersion
  #define MyAppVersion "2.1.0"
#endif

#define MyAppName "双下肢功能动作评估系统"
#define MyAppEnName "LowerLimbAssessApp"
#define MyAppPublisher "双下肢功能动作评估平台"
#define MyAppExeName "LowerLimbAssessApp.exe"
#define MyAppId "{{4B91C6A8-7E2F-4D53-A19C-8F62E4B32026}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppEnName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline dialog
OutputDir=..\dist\installer
OutputBaseFilename=LowerLimbAssessApp_Setup_v{#MyAppVersion}
SetupIconFile=..\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} v{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=no
RestartIfNeededByRun=no
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} 正式交付安装程序

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupWindowTitle=安装 - %1
SetupAppTitle=安装程序
UninstallAppTitle=卸载
UninstallAppFullTitle=卸载 %1
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=立即安装(&I)
ButtonOK=确定
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonYesToAll=全是(&A)
ButtonNo=否(&N)
ButtonNoToAll=全否(&O)
ButtonFinish=完成(&F)
ButtonBrowse=浏览(&R)...
ButtonWizardBrowse=浏览(&R)...
ButtonNewFolder=新建文件夹(&M)
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=本向导将在您的计算机上安装 [name/ver]。%n%n• 已内置传感垫 USB 串口驱动（微软 WHQL 认证），离线电脑安装后插上设备即可识别。%n• 安装过程中可自由勾选是否启用【专机全屏独占】与【开机自动启动】（普通电脑可取消勾选）。%n• 专机维护退出：Ctrl+Shift+Q / Ctrl+Shift+F12 或顶部【帮助 → 退出系统】；切换窗口：Ctrl+Shift+W / F11。
WizardSelectDir=选择安装位置
SelectDirDesc=您希望将 [name] 安装到哪个文件夹？
SelectDirLabel3=安装程序将把 [name] 安装至以下文件夹。
SelectDirBrowseLabel=若要继续，请点击“下一步”。如需更改安装目录，请点击“浏览”。
DiskSpaceGBLabel=至少需要 [gb] GB 的可用磁盘空间。
DiskSpaceMBLabel=至少需要 [mb] MB 的可用磁盘空间。
WizardSelectTasks=选择附加任务
SelectTasksDesc=您希望安装程序执行哪些附加任务？
SelectTasksLabel2=请选择在安装 [name] 时需要执行的附加任务，然后点击“下一步”。
WizardReady=准备安装
ReadyLabel1=安装程序已准备好在您的计算机上安装 [name]。
ReadyLabel2a=点击“立即安装”开始安装，或点击“上一步”修改设置。
ReadyMemoDir=目标位置：
ReadyMemoTasks=附加任务：
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍候...
FinishedHeadingLabel=[name] 安装完成
FinishedLabelNoIcons=安装程序已在您的计算机上完成 [name] 的安装。
FinishedLabel=安装程序已在您的计算机上完成 [name] 的安装。您可以通过桌面或开始菜单快捷方式启动程序。
ClickFinish=点击“完成”退出安装向导。
ExitSetupTitle=退出安装程序
ExitSetupMessage=安装尚未完成。如果现在退出，本软件将不会被安装。%n%n确定要退出安装向导吗？
ConfirmUninstall=确定要彻底卸载 %1 及其程序文件吗？%n（注：为保障科研与评估记录安全，%LOCALAPPDATA%\LowerLimbAssessApp 下的数据库与历史 PDF 报告将被完整保留）
UninstalledAll=%1 已从您的计算机中成功移除。
StatusExtractFiles=正在释放程序文件...
StatusCreateIcons=正在创建快捷方式...
StatusCreateIniEntries=正在写入配置...
StatusCreateRegistryEntries=正在注册卸载信息...
StatusRegisterFiles=正在注册组件...
StatusSavingUninstall=正在保存卸载信息...
StatusRunProgram=正在完成安装...
StatusRollback=正在回滚更改...

[CustomMessages]
AdditionalIcons=快捷方式：
CreateDesktopIcon=创建桌面快捷方式(&D)
HardwareDriver=硬件驱动：
InstallCh340Driver=安装足底压力传感垫 USB 串口驱动（CH340 微软认证版，推荐首次安装勾选）
InstallingDriver=正在安装足底压力传感垫 USB 串口驱动，请稍候...
KioskGroup=专机与启动选项（普通办公或测试电脑可取消勾选）：
EnableKioskMode=启用严格专机全屏模式（无边框全屏独占，按 Ctrl+Shift+Q 或顶部【帮助 → 退出系统】退出）
EnableAutoStart=开机自动启动双下肢功能动作评估系统（医院专机 / 演示终端推荐）
LaunchingApp=正在启动 %1...
LaunchProgram=立即启动 %1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "installdriver"; Description: "{cm:InstallCh340Driver}"; GroupDescription: "{cm:HardwareDriver}"
Name: "kioskmode"; Description: "{cm:EnableKioskMode}"; GroupDescription: "{cm:KioskGroup}"
Name: "autostart"; Description: "{cm:EnableAutoStart}"; GroupDescription: "{cm:KioskGroup}"

[Files]
; 打包 PyInstaller onedir 产出的完整目录
Source: "..\dist\LowerLimbAssessApp\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 安装模式标记文件：告知客户端严格分离受试者数据至 %LOCALAPPDATA%\LowerLimbAssessApp
Source: "installed_mode.marker"; DestDir: "{app}"; DestName: ".installed_mode"; Flags: ignoreversion
; 内置微软 WHQL 认证 CH340 USB 串口驱动（x64 v3.9.2024.09，支持离线裸机即插即用）
Source: "drivers\ch340\*"; DestDir: "{app}\drivers\ch340"; Flags: ignoreversion recursesubdirs createallsubdirs

[Registry]
; 按安装勾选写入专机全屏标志（未勾选时显式写 0，重装可即时关闭专机模式；卸载时自动清除）
Root: HKA; Subkey: "Software\LowerLimbAssessApp"; ValueType: dword; ValueName: "KioskMode"; ValueData: "1"; Flags: uninsdeletekey; Tasks: kioskmode
Root: HKA; Subkey: "Software\LowerLimbAssessApp"; ValueType: dword; ValueName: "KioskMode"; ValueData: "0"; Flags: uninsdeletekey; Tasks: not kioskmode
; 按安装勾选写入 Windows 开机自启动注册表项（卸载时自动清除）
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "LowerLimbAssessApp"; ValueData: """{app}\{#MyAppExeName}"" --kiosk"; Flags: uninsdeletevalue; Tasks: autostart and kioskmode
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "LowerLimbAssessApp"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: autostart and not kioskmode

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--kiosk"; Tasks: kioskmode
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: not kioskmode
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--kiosk"; Tasks: desktopicon and kioskmode
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon and not kioskmode

[Run]
; 管理员模式直接静默注册驱动至 Windows DriverStore（离线裸机未插线也会预注册，后续插上自动识别）
Filename: "{sys}\pnputil.exe"; Parameters: "/add-driver ""{app}\drivers\ch340\CH341SER.INF"" /install"; StatusMsg: "{cm:InstallingDriver}"; Tasks: installdriver; Check: IsAdmin; Flags: runhidden waituntilterminated
; 非管理员交互安装时通过 UAC 提权注册驱动（用户取消提权也不影响主软件安装）
Filename: "{sys}\pnputil.exe"; Parameters: "/add-driver ""{app}\drivers\ch340\CH341SER.INF"" /install"; Verb: "runas"; StatusMsg: "{cm:InstallingDriver}"; Tasks: installdriver; Check: ShouldElevateDriverInstall; Flags: shellexec runhidden waituntilterminated skipifsilent
; 勾选专机模式时：安装完成自动触发全屏启动；未勾选时：完成页提供常规启动勾选项
Filename: "{app}\{#MyAppExeName}"; Parameters: "--kiosk"; StatusMsg: "{cm:LaunchingApp,{#StringChange(MyAppName, '&', '&&')}}"; Tasks: kioskmode; Flags: nowait skipifsilent
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Tasks: not kioskmode; Flags: nowait postinstall skipifsilent

[Code]
function ShouldElevateDriverInstall: Boolean;
begin
  Result := (not IsAdmin) and (not WizardSilent);
end;

procedure TerminateRunningApp;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    // 升级覆盖前自动结束可能仍在全屏锁定的旧进程，避免文件占用
    TerminateRunningApp;
  end
  else if CurStep = ssPostInstall then
  begin
    // 若重装时取消勾选“开机自动启动”，主动清理历史遗留的 Run 注册表项
    if not WizardIsTaskSelected('autostart') then
      RegDeleteValue(HKEY_AUTO, 'Software\Microsoft\Windows\CurrentVersion\Run', 'LowerLimbAssessApp');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    // 卸载前自动结束运行中的主程序（即使处于严格专机模式也能一键彻底卸载）
    TerminateRunningApp;
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    RegDeleteValue(HKEY_AUTO, 'Software\Microsoft\Windows\CurrentVersion\Run', 'LowerLimbAssessApp');
    RegDeleteKeyIncludingSubkeys(HKEY_AUTO, 'Software\LowerLimbAssessApp');
  end;
end;
