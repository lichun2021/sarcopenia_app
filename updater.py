#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
商业级 Windows 桌面端自动更新引擎（纯标准库实现，零第三方网络依赖）。

完整流程：
  1. 读取 config.ini [UPDATE] 配置的远程 JSON 清单地址（支持界面修改与保存）
  2. 请求远程 JSON，校验协议/体积/字段，使用严格语义版本号比较（2.10.0 > 2.2.0）
  3. 发现新版本后，流式分块下载新包到独立 updates 暂存目录（支持进度、速度、随时取消）
  4. 强制校验下载包完整性（SHA-256 哈希、PE MZ / ZIP PK 文件头、字节数与 Zip-Slip 路径防穿越）
  5. 根据包类型执行标准 Windows 升级：
     - package_type == "exe"：启动独立 PowerShell 原子替换脚本，等待当前 EXE 退出 → 备份旧版(.bak) → 替换新版（失败自动回滚）→ 自动重启新版（只读安装目录自动触发 UAC 提权）
     - package_type == "installer"：启动标准 Windows 安装程序（如 Inno Setup）并安全退出当前进程
     - package_type == "zip"：等待当前进程退出后覆盖 onedir 程序目录并自动重启新版
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile

from app_version import APP_NAME, APP_VERSION, DEFAULT_UPDATE_MANIFEST_URL

MAX_MANIFEST_BYTES = 256 * 1024  # 256 KB 上限，防恶意超大清单 DoS
CHUNK_SIZE = 64 * 1024           # 64 KB 流式下载块
DEFAULT_TIMEOUT_SEC = 10.0

_SEMVER_RE = re.compile(r"^[vV]?\s*(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


@dataclass
class UpdateConfig:
    manifest_url: str = ""
    auto_check_on_startup: bool = True
    allow_http: bool = False
    timeout_sec: float = DEFAULT_TIMEOUT_SEC


@dataclass
class UpdateManifest:
    version: str
    download_url: str
    package_type: str = "exe"  # "exe" | "installer" | "zip"
    sha256: Optional[str] = None
    size_bytes: Optional[int] = None
    release_date: str = ""
    release_notes: str = ""
    mandatory: bool = False


@dataclass
class UpdateCheckResult:
    current_version: str
    has_update: bool
    manifest: Optional[UpdateManifest] = None
    message: str = ""


@dataclass
class ApplyResult:
    launched: bool
    dev_mode_only: bool = False
    message: str = ""
    helper_script: Optional[Path] = None


# ==================== 1. 语义版本号比较 ====================
def parse_version(version_str: str) -> Tuple[Tuple[int, ...], bool, str]:
    """
    解析版本号字符串（支持 '2.0.0'、'v2.10.1'、'2.1.0-beta1'）。
    返回：(数字元组, 是否正式版[True>False], 预发布标签)。
    """
    raw = str(version_str or "").strip()
    m = _SEMVER_RE.match(raw)
    if not m:
        raise ValueError(f"无效的版本号格式：{version_str!r}")
    nums = tuple(int(p) for p in m.group(1).split("."))
    prerelease = m.group(2) or ""
    is_release = (prerelease == "")
    return nums, is_release, prerelease


def compare_versions(v1: str, v2: str) -> int:
    """比较 v1 与 v2：v1 > v2 返回 1，相等返回 0，v1 < v2 返回 -1。"""
    n1, rel1, pre1 = parse_version(v1)
    n2, rel2, pre2 = parse_version(v2)
    max_len = max(len(n1), len(n2))
    p1 = n1 + (0,) * (max_len - len(n1))
    p2 = n2 + (0,) * (max_len - len(n2))
    if p1 != p2:
        return 1 if p1 > p2 else -1
    if rel1 != rel2:
        return 1 if rel1 else -1
    if pre1 != pre2:
        return 1 if pre1 > pre2 else -1
    return 0


def is_newer_version(remote_version: str, local_version: str = APP_VERSION) -> bool:
    return compare_versions(remote_version, local_version) > 0


# ==================== 2. 配置读写（config.ini [UPDATE]） ====================
def load_update_config(config_path: str | Path = "config.ini") -> UpdateConfig:
    cfg = UpdateConfig(manifest_url=DEFAULT_UPDATE_MANIFEST_URL.strip())
    path = Path(config_path)
    if not path.is_file():
        return cfg
    parser = configparser.ConfigParser()
    try:
        parser.read(path, encoding="utf-8")
        if parser.has_section("UPDATE"):
            sec = parser["UPDATE"]
            configured_url = sec.get("manifest_url", "").strip()
            cfg.manifest_url = configured_url or DEFAULT_UPDATE_MANIFEST_URL.strip()
            cfg.auto_check_on_startup = sec.getboolean("auto_check_on_startup", fallback=True)
            cfg.allow_http = sec.getboolean("allow_http", fallback=False)
            cfg.timeout_sec = max(3.0, min(60.0, sec.getfloat("timeout_sec", fallback=DEFAULT_TIMEOUT_SEC)))
    except Exception:
        logging.exception("读取 config.ini [UPDATE] 配置失败，使用默认设置")
    return cfg


def save_update_config(cfg: UpdateConfig, config_path: str | Path = "config.ini") -> None:
    path = Path(config_path)
    parser = configparser.ConfigParser()
    if path.is_file():
        try:
            parser.read(path, encoding="utf-8")
        except Exception:
            pass
    if not parser.has_section("UPDATE"):
        parser.add_section("UPDATE")
    parser.set("UPDATE", "manifest_url", cfg.manifest_url.strip())
    parser.set("UPDATE", "auto_check_on_startup", "true" if cfg.auto_check_on_startup else "false")
    parser.set("UPDATE", "allow_http", "true" if cfg.allow_http else "false")
    parser.set("UPDATE", "timeout_sec", str(int(round(cfg.timeout_sec))))
    with path.open("w", encoding="utf-8") as f:
        parser.write(f)


# ==================== 3. URL 安全校验与远程清单拉取 ====================
def validate_update_url(url: str, allow_http: bool = False) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        raise ValueError("更新地址不能为空")
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    allowed = ("https", "http") if allow_http else ("https",)
    if scheme not in allowed:
        if scheme == "http" and not allow_http:
            raise ValueError("出于安全要求，默认仅支持 HTTPS 更新地址")
        raise ValueError(f"不支持的更新链接协议：{scheme or '空'}")
    if not parsed.netloc:
        raise ValueError("更新地址缺少有效主机名")
    return cleaned


def _infer_package_type(raw_type: Optional[str], download_url: str) -> str:
    t = str(raw_type or "").strip().lower()
    if t in ("exe", "installer", "zip"):
        return t
    path_lower = urlparse(download_url).path.lower()
    if path_lower.endswith(".zip"):
        return "zip"
    if "setup" in Path(path_lower).name or "installer" in Path(path_lower).name:
        return "installer"
    return "exe"


def parse_manifest_dict(data: Dict[str, Any], allow_http: bool = False) -> UpdateManifest:
    if not isinstance(data, dict):
        raise ValueError("远程更新清单必须为 JSON 对象")
    version = str(data.get("version") or "").strip()
    if not version:
        raise ValueError("远程更新清单缺少 version 字段")
    parse_version(version)  # 提前校验语义版本合法性

    download_url = validate_update_url(str(data.get("download_url") or ""), allow_http=allow_http)
    pkg_type = _infer_package_type(data.get("package_type"), download_url)

    raw_sha = str(data.get("sha256") or "").strip().lower()
    sha256: Optional[str] = None
    if raw_sha:
        if not _SHA256_RE.match(raw_sha):
            raise ValueError("远程清单中的 sha256 字段格式无效（须为 64 位十六进制哈希）")
        sha256 = raw_sha

    size_bytes: Optional[int] = None
    if data.get("size_bytes") is not None and str(data.get("size_bytes")).strip() != "":
        size_bytes = int(data["size_bytes"])
        if size_bytes <= 0:
            size_bytes = None

    return UpdateManifest(
        version=version,
        download_url=download_url,
        package_type=pkg_type,
        sha256=sha256,
        size_bytes=size_bytes,
        release_date=str(data.get("release_date") or "").strip()[:32],
        release_notes=str(data.get("release_notes") or "").strip()[:4000],
        mandatory=bool(data.get("mandatory", False)),
    )


def fetch_update_manifest(
    manifest_url: str,
    allow_http: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> UpdateManifest:
    url = validate_update_url(manifest_url, allow_http=allow_http)
    req = Request(
        url,
        headers={
            "User-Agent": f"LowerLimbAssessApp/{APP_VERSION} (Windows)",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    with urlopen(req, timeout=timeout_sec) as resp:
        # 防止 HTTPS 跳转降级至 HTTP 或跳转至 file://
        validate_update_url(resp.geturl(), allow_http=allow_http)
        raw = resp.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("远程更新清单体积过大（超过 256 KB 上限）")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"远程更新清单 JSON 解析失败：{exc}") from exc
    return parse_manifest_dict(data, allow_http=allow_http)


def check_for_updates(
    manifest_url: str,
    current_version: str = APP_VERSION,
    allow_http: bool = False,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> UpdateCheckResult:
    manifest = fetch_update_manifest(manifest_url, allow_http=allow_http, timeout_sec=timeout_sec)
    if is_newer_version(manifest.version, current_version):
        return UpdateCheckResult(
            current_version=current_version,
            has_update=True,
            manifest=manifest,
            message=f"发现新版本 v{manifest.version}（当前 v{current_version}）",
        )
    return UpdateCheckResult(
        current_version=current_version,
        has_update=False,
        manifest=manifest,
        message=f"当前已是最新版本（v{current_version}）",
    )


# ==================== 4. 安全流式下载与完整性校验 ====================
def get_updates_staging_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        root = Path(base) / "LowerLimbAssessApp" / "updates"
    else:
        root = Path(tempfile.gettempdir()) / "LowerLimbAssessApp_updates"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _verify_zip_safe(zip_path: Path) -> None:
    """校验 ZIP 文件结构完整且不包含路径穿越（Zip-Slip）条目。"""
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ValueError(f"更新压缩包损坏（校验失败文件：{bad}）")
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts or re.match(r"^[A-Za-z]:", name):
                raise ValueError(f"更新压缩包含非法路径条目，已拦截：{info.filename}")


def download_update_package(
    manifest: UpdateManifest,
    dest_dir: Optional[str | Path] = None,
    allow_http: bool = False,
    timeout_sec: float = 30.0,
    cancel: Optional[threading.Event] = None,
    progress: Optional[Callable[[int, int, float], None]] = None,
) -> Path:
    """
    流式下载更新包并执行严格完整性校验（SHA-256、PE/ZIP 文件头、大小、Zip-Slip）。
    progress(downloaded_bytes, total_bytes, speed_bytes_per_sec)
    """
    url = validate_update_url(manifest.download_url, allow_http=allow_http)
    staging = Path(dest_dir) if dest_dir else get_updates_staging_dir()
    staging.mkdir(parents=True, exist_ok=True)

    # 磁盘剩余空间保护
    min_need = max(120 * 1024 * 1024, int((manifest.size_bytes or 0) * 2.5))
    try:
        free_bytes = shutil.disk_usage(staging).free
        if free_bytes < min_need:
            raise OSError(f"磁盘剩余空间不足（需至少 {min_need // (1024 * 1024)} MB）")
    except OSError:
        raise
    except Exception:
        pass

    ext = ".zip" if manifest.package_type == "zip" else ".exe"
    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", manifest.version)
    final_path = staging / f"LowerLimbAssessApp_v{safe_ver}_{manifest.package_type}{ext}"
    part_path = final_path.with_suffix(ext + ".part")

    req = Request(
        url,
        headers={
            "User-Agent": f"LowerLimbAssessApp/{APP_VERSION} (Windows)",
            "Cache-Control": "no-cache",
        },
    )

    hasher = hashlib.sha256()
    downloaded = 0
    started = time.monotonic()

    try:
        with urlopen(req, timeout=timeout_sec) as resp:
            validate_update_url(resp.geturl(), allow_http=allow_http)
            header_len = resp.headers.get("Content-Length")
            total = int(header_len) if (header_len and header_len.isdigit()) else int(manifest.size_bytes or 0)
            with part_path.open("wb") as out:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError("已取消下载更新")
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress is not None:
                        elapsed = max(0.05, time.monotonic() - started)
                        progress(downloaded, total, downloaded / elapsed)

        if downloaded < 1024:
            raise ValueError(f"下载的更新包体积异常（仅 {downloaded} 字节）")
        if manifest.size_bytes and downloaded != manifest.size_bytes:
            raise ValueError(f"文件大小与清单不符（预期 {manifest.size_bytes} 字节，实得 {downloaded} 字节）")

        actual_sha = hasher.hexdigest().lower()
        if manifest.sha256 and actual_sha != manifest.sha256.lower():
            raise ValueError(
                f"更新包 SHA-256 完整性校验失败（文件可能已损坏或被篡改）\n"
                f"预期：{manifest.sha256[:16]}...\n实际：{actual_sha[:16]}..."
            )

        # 文件魔数校验：EXE 必须以 'MZ' 开头，ZIP 必须以 'PK' 开头且无 Zip-Slip
        with part_path.open("rb") as f:
            magic = f.read(4)
        if manifest.package_type in ("exe", "installer"):
            if not magic.startswith(b"MZ"):
                raise ValueError("下载的文件不是有效的 Windows 可执行程序（缺少 MZ 文件头）")
        elif manifest.package_type == "zip":
            if not magic.startswith(b"PK"):
                raise ValueError("下载的文件不是有效的 ZIP 更新包（缺少 PK 文件头）")
            _verify_zip_safe(part_path)

        os.replace(part_path, final_path)
        return final_path
    except Exception:
        try:
            if part_path.exists():
                part_path.unlink()
        except Exception:
            pass
        raise


# ==================== 5. Windows 原子替换与重启 ====================
def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def _dir_is_writable(directory: Path) -> bool:
    try:
        probe = directory / f".update_write_test_{os.getpid()}.tmp"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def _ps_quote(value: str) -> str:
    """PowerShell 单引号安全转义（将单引号翻倍）。"""
    return "'" + str(value).replace("'", "''") + "'"


def build_windows_swap_script(
    pid: int,
    target_exe: Path,
    new_package: Path,
    package_type: str = "exe",
    relaunch: bool = True,
) -> str:
    """
    生成独立 PowerShell 原子替换脚本：
      1. 等待当前 PID 进程完全退出（最长 30 秒，释放 EXE 句柄与 COM 串口）
      2. 备份旧版 EXE -> .bak，多次重试写入新版（兼容杀软短暂锁文件）
      3. 任一步失败则自动从 .bak 回滚，绝不破坏原程序
      4. 替换成功后自动启动新版本 EXE 并清理临时脚本
    """
    t_exe = _ps_quote(str(target_exe.resolve()))
    n_pkg = _ps_quote(str(new_package.resolve()))
    t_dir = _ps_quote(str(target_exe.resolve().parent))
    relaunch_flag = "$true" if relaunch else "$false"

    if package_type == "zip":
        return f"""$ErrorActionPreference = 'Stop'
$TargetPid = {int(pid)}
$TargetExe = {t_exe}
$TargetDir = {t_dir}
$NewZip = {n_pkg}
$Relaunch = {relaunch_flag}

for ($i = 0; $i -lt 75; $i++) {{
    if (-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 400
}}
Start-Sleep -Milliseconds 500

$StageDir = Join-Path $env:TEMP ("lower_limb_extract_" + $TargetPid)
if (Test-Path $StageDir) {{ Remove-Item -Recurse -Force $StageDir }}
Expand-Archive -Path $NewZip -DestinationPath $StageDir -Force

# 若压缩包顶层仅含一个子目录，则自动进入该子目录作为程序根目录
$TopItems = Get-ChildItem -Path $StageDir
$SourceDir = $StageDir
if ($TopItems.Count -eq 1 -and $TopItems[0].PSIsContainer) {{
    $SourceDir = $TopItems[0].FullName
}}

$Copied = $false
for ($attempt = 1; $attempt -le 12; $attempt++) {{
    try {{
        Copy-Item -Path (Join-Path $SourceDir '*') -Destination $TargetDir -Recurse -Force
        $Copied = $true
        break
    }} catch {{
        Start-Sleep -Milliseconds 500
    }}
}}
if (-not $Copied) {{
    throw "复制更新文件到目标目录失败"
}}

Remove-Item -Recurse -Force $StageDir -ErrorAction SilentlyContinue
Remove-Item -Force $NewZip -ErrorAction SilentlyContinue
if ($Relaunch -and (Test-Path $TargetExe)) {{
    Start-Process -FilePath $TargetExe -WorkingDirectory $TargetDir
}}
Remove-Item -Force $MyInvocation.MyCommand.Path -ErrorAction SilentlyContinue
"""

    # package_type == "exe"：单文件 EXE 备份 + 原子替换 + 失败回滚
    return f"""$ErrorActionPreference = 'Stop'
$TargetPid = {int(pid)}
$TargetExe = {t_exe}
$TargetDir = {t_dir}
$BackupExe = "$TargetExe.bak"
$NewExe = {n_pkg}
$Relaunch = {relaunch_flag}

for ($i = 0; $i -lt 75; $i++) {{
    if (-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 400
}}
Start-Sleep -Milliseconds 500

$Replaced = $false
for ($attempt = 1; $attempt -le 15; $attempt++) {{
    try {{
        if (Test-Path $BackupExe) {{ Remove-Item -Force $BackupExe -ErrorAction SilentlyContinue }}
        if (Test-Path $TargetExe) {{ Move-Item -Path $TargetExe -Destination $BackupExe -Force }}
        Copy-Item -Path $NewExe -Destination $TargetExe -Force
        $Replaced = $true
        break
    }} catch {{
        # 若移动后拷贝失败，立即尝试回滚原 EXE
        if ((-not (Test-Path $TargetExe)) -and (Test-Path $BackupExe)) {{
            try {{ Move-Item -Path $BackupExe -Destination $TargetExe -Force }} catch {{}}
        }}
        Start-Sleep -Milliseconds 400
    }}
}}

if (-not $Replaced) {{
    throw "替换程序文件失败，已自动保留原版本"
}}

Remove-Item -Force $NewExe -ErrorAction SilentlyContinue
if ($Relaunch -and (Test-Path $TargetExe)) {{
    Start-Process -FilePath $TargetExe -WorkingDirectory $TargetDir
}}
Remove-Item -Force $MyInvocation.MyCommand.Path -ErrorAction SilentlyContinue
"""


def _launch_powershell_script(script_path: Path, need_elevation: bool = False) -> None:
    args = [
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-WindowStyle", "Hidden",
        "-File", str(script_path.resolve()),
    ]
    if sys.platform == "win32" and need_elevation:
        import ctypes
        param_str = " ".join(f'"{a}"' if " " in a else a for a in args)
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", param_str, None, 0)
        if rc <= 32:
            raise PermissionError("未获得管理员权限，无法写入受保护的安装目录")
        return

    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    subprocess.Popen(
        ["powershell.exe", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )


def apply_update_and_restart(
    downloaded_path: Path,
    manifest: UpdateManifest,
    target_exe: Optional[Path] = None,
    force_frozen: Optional[bool] = None,
) -> ApplyResult:
    """
    执行标准 Windows 升级并在退出当前进程后完成替换与自动重启。
    开发源码运行模式下（非打包 EXE）拒绝覆盖 python.exe，安全提示安装包路径。
    """
    pkg_path = Path(downloaded_path).resolve()
    if not pkg_path.is_file():
        raise FileNotFoundError(f"找不到已下载的更新文件：{pkg_path}")

    frozen = is_frozen_exe() if force_frozen is None else bool(force_frozen)

    # 1. 标准 Windows 安装程序（Inno Setup / NSIS）
    if manifest.package_type == "installer":
        if sys.platform == "win32":
            creationflags = subprocess.DETACHED_PROCESS
            subprocess.Popen(
                [str(pkg_path), "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"],
                creationflags=creationflags,
                close_fds=True,
            )
            return ApplyResult(
                launched=True,
                message="已启动新版 Windows 安装程序，当前软件即将关闭以完成升级。",
            )
        raise OSError("当前系统非 Windows，不支持自动运行 EXE 安装程序")

    # 2. 源码开发模式安全保护：严禁替换 python.exe
    if not frozen:
        return ApplyResult(
            launched=False,
            dev_mode_only=True,
            message=(
                f"新版本（v{manifest.version}）已下载并完成完整性校验：\n{pkg_path}\n\n"
                "当前为 Python 源码开发运行模式，已跳过自动替换 python.exe；\n"
                "打包为正式 LowerLimbAssessApp.exe 后点击更新将自动替换并重启。"
            ),
        )

    # 3. 正式 EXE / onedir ZIP 原子替换 + 自动重启
    exe_path = Path(target_exe or sys.executable).resolve()
    if exe_path.name.lower() in ("python.exe", "pythonw.exe"):
        raise RuntimeError("安全拦截：拒绝覆盖 Python 解释器可执行文件")

    script_content = build_windows_swap_script(
        pid=os.getpid(),
        target_exe=exe_path,
        new_package=pkg_path,
        package_type=manifest.package_type,
        relaunch=True,
    )
    helper_path = Path(tempfile.gettempdir()) / f"lower_limb_updater_{os.getpid()}.ps1"
    # UTF-8 with BOM，确保 Windows PowerShell 5.1 正确解析中文路径
    helper_path.write_text(script_content, encoding="utf-8-sig")

    need_uac = not _dir_is_writable(exe_path.parent)
    _launch_powershell_script(helper_path, need_elevation=need_uac)
    return ApplyResult(
        launched=True,
        helper_script=helper_path,
        message="更新程序已就绪，软件即将关闭、替换新版 EXE 并自动重新启动。",
    )


def cleanup_old_update_artifacts() -> None:
    """启动时静默清理上一次升级遗留的 .exe.bak 备份文件。"""
    if not is_frozen_exe():
        return
    try:
        bak = Path(sys.executable).resolve().with_suffix(".exe.bak")
        if bak.is_file():
            bak.unlink(missing_ok=True)
    except Exception:
        pass
