"""Prepare the packaged EXE's runtime data directory before importing desktop modules."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile


def _resolve_local_appdata() -> Path:
    raw = os.environ.get("LOCALAPPDATA")
    if raw:
        return Path(raw)
    return Path.home() / "AppData" / "Local"


def _restrict_private_dir_acl(target: Path) -> None:
    if sys.platform != "win32":
        return
    username = os.environ.get("USERNAME")
    if not username:
        return
    domain = os.environ.get("USERDOMAIN")
    principal = f"{domain}\\{username}" if domain else username
    try:
        subprocess.run(
            [
                "icacls",
                str(target),
                "/inheritance:r",
                "/grant:r",
                "*S-1-5-18:(OI)(CI)F",
                "*S-1-5-32-544:(OI)(CI)F",
                f"{principal}:(OI)(CI)F",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        pass


def prepare_portable_directory():
    app_dir = Path(sys.executable).resolve().parent
    # 若通过正式安装程序安装（带 .installed_mode 标记），强制实现“程序与患者数据分离”，
    # 确保后续升级或卸载覆盖程序目录时绝对不触碰患者历史数据库与 PDF 报告。
    force_appdata = (app_dir / ".installed_mode").is_file()

    data_directory = None
    used_appdata = False
    if not force_appdata:
        try:
            with TemporaryFile(dir=app_dir):
                pass
            data_directory = app_dir
        except OSError:
            data_directory = None

    if data_directory is None:
        data_directory = _resolve_local_appdata() / "LowerLimbAssessApp"
        existed = data_directory.exists()
        data_directory.mkdir(parents=True, exist_ok=True)
        used_appdata = True
        if not existed:
            _restrict_private_dir_acl(data_directory)

    os.chdir(data_directory)
    meipass = Path(getattr(sys, "_MEIPASS", app_dir))
    for name in ("config.ini", "icon.ico"):
        source = app_dir / name
        if not source.is_file():
            source = meipass / name
        if not source.is_file():
            continue
        dest = data_directory / name
        if dest.resolve() == source.resolve():
            continue
        try:
            with dest.open("xb") as output:
                output.write(source.read_bytes())
        except FileExistsError:
            pass
        except OSError:
            pass

    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.reconfigure(errors="backslashreplace")
            except Exception:
                pass

    return data_directory, used_appdata


prepare_portable_directory()
