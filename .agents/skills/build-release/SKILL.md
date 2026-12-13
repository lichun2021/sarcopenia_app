---
name: build-release
description: >-
  Build and package the commercial Windows installer for 双下肢功能动作评估系统 V2.0
  with automatic semantic version bumping (e.g. 2.0.0 -> 2.0.1), unit test & zero-scipy
  verification, PyInstaller onedir bundling, Inno Setup 6 compilation (with WHQL CH340
  driver and kiosk registry auto-start), and latest.json manifest generation.
  Use this skill whenever the user asks to package, build an installer, release a new
  version, or bump version and rebuild the EXE/Setup.
---

# 双下肢功能动作评估系统 V2.0 — 正式发版与自动递增版本打包技能

本技能封装本项目的商业化 Windows 正式安装包一键构建流程。**每次执行默认自动将 `APP_VERSION` 修订号 +1（如 `2.0.0` → `2.0.1` → `2.0.2`）**，并在构建失败时自动回滚版本号，避免产生无效版本跳号。

## 打包前检查

1. 确认当前工作区处于项目根目录 `d:\projects\sarcopenia_app`。
2. 根据用户需求确定版本升级模式：
   - **常规打包（默认）**：`-Bump patch`（`2.0.0` → `2.0.1`）
   - **功能迭代发版**：`-Bump minor`（`2.0.1` → `2.1.0`）
   - **大版本发版**：`-Bump major`（`2.0.1` → `3.0.0`）
   - **仅重编不改版本**：`-Bump none`
   - **指定明确版本号**：`-SetVersion 2.2.0`
3. 若用户提供了本次发版的更新日志（`release_notes`），通过 `-ReleaseNotes "..."` 传入；未提供时脚本自动基于最新提交信息生成。

## 标准执行步骤

1. **执行一键构建脚本**（自动完成：递增版本号 → 全量单元测试 → 零 `scipy` 导入自检 → PyInstaller 目录版打包 → Inno Setup 6 编译含 WHQL CH340 驱动与专机注册表的安装包 → 生成 `latest.json` 与 SHA-256）：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "d:\projects\sarcopenia_app\build_release.ps1"
   ```

   可选参数示例：
   - 次版本升级：`.\build_release.ps1 -Bump minor`
   - 指定版本号：`.\build_release.ps1 -SetVersion 2.1.0`
   - 不升级版本号重打：`.\build_release.ps1 -Bump none`
   - 仅跳过耗时测试（紧急重编）：`.\build_release.ps1 -SkipTests`
   - 版本号独立工具：[bump_version.py](./scripts/bump_version.py)

2. **检查构建输出**：
   - 确认输出中显示 `正式交付安装包构建成功！`
   - 确认以下产物已生成且版本号一致：
     - `dist\installer\LowerLimbAssessApp_Setup_v<NEW_VERSION>.exe`
     - `dist\installer\latest.json`（含对应 `version`、`sha256`、`size_bytes`、`package_type: "installer"`）
     - `dist\LowerLimbAssessApp\LowerLimbAssessApp.exe`
   - 若脚本中途报错，检查是否已自动将 `app_version.py` 与 `installer\LowerLimbAssessApp.iss` 回滚至旧版本号，修复问题后再重试。

3. **提交版本变更（推荐）**：
   - 打包成功后，将自动更新的 `app_version.py` 与 `installer/LowerLimbAssessApp.iss`（以及本次待发布的代码改动，排除 `dist/`、`build/`、`tmp/`）提交至 Git，例如：
     `git commit -m "chore(release): 发布 v<NEW_VERSION> 正式安装包"`

4. **向用户汇报交付清单**：
   - 明确告知 **版本号变更**（如 `v2.0.0` → `v2.0.1`）
   - 提供安装包可点击路径、文件体积（MB）、SHA-256 校验码与 `latest.json` 路径。

## 关键约定（切勿破坏）

- **版本号单一事实来源**：`app_version.py` 中的 `APP_VERSION`（同步写入 `installer/LowerLimbAssessApp.iss` 并保留 UTF-8 BOM）。
- **零 `scipy` 约束**：`LowerLimbAssessApp.spec` 必须保持排除 `scipy`，确保安装包维持在 ~31 MB 与 3 秒冷启动。
- **一体化交付项**：必须保留 `installer/drivers/ch340/`（微软 WHQL 认证驱动）与 `installer/LowerLimbAssessApp.iss` 中的 `[Registry]` 开机全屏自启/专机模式配置。
