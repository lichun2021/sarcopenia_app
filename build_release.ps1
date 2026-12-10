# 智能肌少症检测系统 V2.0 — 正式交付一键构建脚本
# 执行：干净导入自检 -> PyInstaller 目录版打包 -> Inno Setup 6 安装包编译 -> SHA-256 与 latest.json 生成

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "========================================" -ForegroundColor Cyan
Write-Host " 智能肌少症检测系统 V2.0 - 正式交付构建 " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

# 1. 读取单一事实来源版本号
$appVersion = (python -c "import app_version; print(app_version.APP_VERSION)").Trim()
if (-not $appVersion) {
    throw "无法从 app_version.py 读取 APP_VERSION"
}
Write-Host "[1/5] 当前发布版本: v$appVersion" -ForegroundColor Green

# 2. 干净环境模块导入与零 scipy 依赖自检
Write-Host "[2/5] 执行发布前模块导入与零 scipy 自检..."
python -c "import sys; import pressure_sensor_ui, detection_wizard_ui, visualization, analysis_job, updater, update_dialog_ui, security_utils, app_runtime, assessment_engine.pdf_report, assessment_engine.report_visuals; assert not any(m=='scipy' or m.startswith('scipy.') for m in sys.modules), 'unexpected scipy import'; print('Import self-check OK')"
if ($LASTEXITCODE -ne 0) {
    throw "模块导入自检失败"
}

# 3. 执行 PyInstaller onedir 打包
Write-Host "[3/5] 使用 PyInstaller 构建目录版 (dist\SarcopeniaApp)..."
python -m PyInstaller --clean --noconfirm SarcopeniaApp.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败"
}
if (-not (Test-Path "dist\SarcopeniaApp\SarcopeniaApp.exe")) {
    throw "未生成 dist\SarcopeniaApp\SarcopeniaApp.exe"
}

# 4. 查找 Inno Setup 6 编译器 ISCC.exe 并编译安装包
Write-Host "[4/5] 编译 Windows 正式安装程序 (Inno Setup 6)..."
$isccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    $cmd = Get-Command iscc -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}
if (-not $iscc) {
    throw "未找到 Inno Setup 6 (ISCC.exe)。请先执行: winget install --id JRSoftware.InnoSetup -e --scope user"
}

if (-not (Test-Path "installer\drivers\ch340\CH341SER.INF")) {
    throw "缺少内置 CH340 驱动包: installer\drivers\ch340\CH341SER.INF"
}

& $iscc "/DMyAppVersion=$appVersion" "installer\SarcopeniaApp.iss"
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup 编译失败"
}

# 5. 生成安装包校验指纹与远程更新清单模板
$installerPath = Join-Path $PSScriptRoot "dist\installer\SarcopeniaApp_Setup_v$appVersion.exe"
if (-not (Test-Path $installerPath)) {
    throw "未找到安装包产物: $installerPath"
}

$hash = (Get-FileHash -Path $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
$sizeBytes = (Get-Item $installerPath).Length
$sizeMB = [Math]::Round($sizeBytes / 1MB, 2)
$today = Get-Date -Format "yyyy-MM-dd"

$manifestObj = [ordered]@{
    version       = $appVersion
    download_url  = "https://your-server.example.com/releases/SarcopeniaApp_Setup_v$appVersion.exe"
    package_type  = "installer"
    sha256        = $hash
    size_bytes    = $sizeBytes
    release_date  = $today
    mandatory     = $false
    release_notes = "1. 完成商业化 P0/P1 安全加固（单实例保护、报告路径白名单、防注入、审计日志与在线热备份）`n2. 移除 scipy 依赖并切换目录版 + 标准安装程序，实现秒级启动与程序/患者数据分离`n3. 内置远程 JSON 自动检查更新与无缝覆盖升级"
}
$manifestPath = Join-Path $PSScriptRoot "dist\installer\latest.json"
$manifestJson = $manifestObj | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText($manifestPath, $manifestJson, (New-Object System.Text.UTF8Encoding($false)))

Write-Host ""
Write-Host "========================================" -ForegroundColor Green
Write-Host " 正式交付安装包构建成功！" -ForegroundColor Green
Write-Host " 安装包路径 : $installerPath"
Write-Host " 安装包体积 : $sizeMB MB ($sizeBytes bytes)"
Write-Host " SHA-256    : $hash"
Write-Host " 更新清单   : $manifestPath"
Write-Host "========================================" -ForegroundColor Green
