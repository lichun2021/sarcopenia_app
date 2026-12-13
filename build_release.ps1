# 双下肢功能动作评估系统 V2.0 — 正式交付一键构建脚本
# 默认每次构建自动递增修订号 (patch +1，如 2.0.3 -> 2.0.4)，构建失败自动回滚版本号。
# 流程：自动升版本 -> 单元测试与零 scipy 自检 -> PyInstaller 目录版 -> Inno Setup 6 安装包 -> latest.json

param(
    [ValidateSet("patch", "minor", "major", "none")]
    [string]$Bump = "patch",
    [string]$SetVersion = "",
    [string]$ReleaseNotes = "",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$bumpScript = Join-Path $PSScriptRoot ".agents\skills\build-release\scripts\bump_version.py"
if (-not (Test-Path $bumpScript)) {
    throw "未找到版本号工具脚本: $bumpScript"
}

Write-Host "========================================" -ForegroundColor Cyan
Write-Host " 双下肢功能动作评估系统 V2.0 - 正式交付构建 " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

# 1. 自动升级版本号（支持失败回滚）
$bumpArgs = @($bumpScript, "--root", $PSScriptRoot, "--bump", $Bump)
if ($SetVersion) {
    $bumpArgs += @("--set", $SetVersion)
}
$bumpOutput = python @bumpArgs
if ($LASTEXITCODE -ne 0) {
    throw "自动升级版本号失败"
}

$oldVersion = ""
$appVersion = ""
foreach ($line in $bumpOutput) {
    if ($line -match "^OLD_VERSION=(.+)$") { $oldVersion = $Matches[1].Trim() }
    if ($line -match "^NEW_VERSION=(.+)$") { $appVersion = $Matches[1].Trim() }
}
if (-not $appVersion) {
    throw "无法解析目标版本号"
}

$versionChanged = ($oldVersion -ne "" -and $oldVersion -ne $appVersion)
if ($versionChanged) {
    Write-Host "[1/6] 版本号已自动升级: v$oldVersion -> v$appVersion" -ForegroundColor Green
} else {
    Write-Host "[1/6] 当前发布版本: v$appVersion（未变更版本号）" -ForegroundColor Green
}

try {
    # 2. 运行回归测试（可选跳过）
    if (-not $SkipTests) {
        Write-Host "[2/6] 执行全量单元测试回归..."
        python -m unittest discover -s tests -q
        if ($LASTEXITCODE -ne 0) {
            throw "单元测试未通过，已中止打包"
        }
        Write-Host "Unit tests OK" -ForegroundColor Green
    } else {
        Write-Host "[2/6] 已按参数跳过单元测试 (-SkipTests)" -ForegroundColor Yellow
    }

    # 3. 干净环境模块导入与零 scipy 依赖自检
    Write-Host "[3/6] 执行发布前模块导入与零 scipy 自检..."
    python -c "import sys; import pressure_sensor_ui, detection_wizard_ui, visualization, analysis_job, assessment_config, settings_dialog_ui, updater, update_dialog_ui, security_utils, app_runtime, assessment_engine.pdf_report, assessment_engine.report_visuals; assert not any(m=='scipy' or m.startswith('scipy.') for m in sys.modules), 'unexpected scipy import'; print('Import self-check OK')"
    if ($LASTEXITCODE -ne 0) {
        throw "模块导入自检失败"
    }

    # 4. 执行 PyInstaller onedir 打包
    Write-Host "[4/6] 使用 PyInstaller 构建目录版 (dist\LowerLimbAssessApp)..."
    python -m PyInstaller --clean --noconfirm LowerLimbAssessApp.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 打包失败"
    }
    if (-not (Test-Path "dist\LowerLimbAssessApp\LowerLimbAssessApp.exe")) {
        throw "未生成 dist\LowerLimbAssessApp\LowerLimbAssessApp.exe"
    }

    # 5. 查找 Inno Setup 6 编译器 ISCC.exe 并编译安装包
    Write-Host "[5/6] 编译 Windows 正式安装程序 (Inno Setup 6)..."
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

    # 确保 ISS 文件带 UTF-8 BOM，避免中文向导乱码
    python -c "from pathlib import Path; p = Path('installer/LowerLimbAssessApp.iss'); txt = p.read_text(encoding='utf-8-sig'); p.write_text(txt, encoding='utf-8-sig')"

    & $iscc "/DMyAppVersion=$appVersion" "installer\LowerLimbAssessApp.iss"
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup 编译失败"
    }

    # 6. 生成安装包校验指纹与远程更新清单模板
    Write-Host "[6/6] 生成 SHA-256 指纹与远程更新清单 (latest.json)..."
    $installerPath = Join-Path $PSScriptRoot "dist\installer\LowerLimbAssessApp_Setup_v$appVersion.exe"
    if (-not (Test-Path $installerPath)) {
        throw "未找到安装包产物: $installerPath"
    }

    $hash = (Get-FileHash -Path $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $sizeBytes = (Get-Item $installerPath).Length
    $sizeMB = [Math]::Round($sizeBytes / 1MB, 2)
    $today = Get-Date -Format "yyyy-MM-dd"

    $notes = $ReleaseNotes
    if (-not $notes) {
        $notes = "1. 双下肢功能动作评估系统 v$appVersion 正式交付版本`n2. 支持五类人群分型方案、五态动作质量控制、唯一七维度100分体系与十模块合规报告`n3. 内置微软 WHQL 认证 CH340 串口驱动与专机全屏自启模式"
    }

    $manifestObj = [ordered]@{
        version       = $appVersion
        download_url  = "https://your-server.example.com/releases/LowerLimbAssessApp_Setup_v$appVersion.exe"
        package_type  = "installer"
        sha256        = $hash
        size_bytes    = $sizeBytes
        release_date  = $today
        mandatory     = $false
        release_notes = $notes
    }
    $manifestPath = Join-Path $PSScriptRoot "dist\installer\latest.json"
    $manifestJson = $manifestObj | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText($manifestPath, $manifestJson, (New-Object System.Text.UTF8Encoding($false)))

    Write-Host ""
    Write-Host "========================================" -ForegroundColor Green
    Write-Host " 正式交付安装包构建成功！" -ForegroundColor Green
    Write-Host " 发布版本   : v$appVersion"
    Write-Host " 安装包路径 : $installerPath"
    Write-Host " 安装包体积 : $sizeMB MB ($sizeBytes bytes)"
    Write-Host " SHA-256    : $hash"
    Write-Host " 更新清单   : $manifestPath"
    Write-Host "========================================" -ForegroundColor Green
} catch {
    if ($versionChanged) {
        Write-Host "构建失败，正在自动回滚版本号至 v$oldVersion..." -ForegroundColor Yellow
        python $bumpScript --root $PSScriptRoot --set $oldVersion | Out-Null
    }
    throw
}
