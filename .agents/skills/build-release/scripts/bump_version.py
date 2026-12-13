#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
语义化版本号自动升级工具（供 build-release 技能与 build_release.ps1 调用）。

功能：
  - 读取并更新 app_version.py 中的 APP_VERSION（默认 patch +1：2.0.0 -> 2.0.1）
  - 同步更新 installer/LowerLimbAssessApp.iss 的默认 #define MyAppVersion 兜底值（保留 UTF-8 BOM）
  - 支持 --bump patch|minor|major|none、--set X.Y.Z、--dry-run
  - 严格校验 X.Y.Z 格式，失败时零副作用
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from typing import Tuple


_APP_VER_LINE_RE = re.compile(r'^(APP_VERSION\s*=\s*")(\d+\.\d+\.\d+)(".*)$', re.MULTILINE)
_ISS_VER_LINE_RE = re.compile(r'^(\s*#define\s+MyAppVersion\s+")(\d+\.\d+\.\d+)(".*)$', re.MULTILINE)
_SEMVER_3_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def parse_xyz(version: str) -> Tuple[int, int, int]:
    m = _SEMVER_3_RE.match(str(version or "").strip())
    if not m:
        raise ValueError(f"版本号必须为 X.Y.Z 三段纯数字格式，当前值：{version!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def compute_next_version(current: str, bump: str = "patch", explicit: str = "") -> str:
    if explicit:
        parse_xyz(explicit)
        return explicit.strip()
    major, minor, patch = parse_xyz(current)
    mode = (bump or "patch").strip().lower()
    if mode == "none":
        return f"{major}.{minor}.{patch}"
    if mode == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if mode == "minor":
        return f"{major}.{minor + 1}.0"
    if mode == "major":
        return f"{major + 1}.0.0"
    raise ValueError(f"不支持的 bump 类型：{bump!r}（仅支持 patch / minor / major / none）")


def read_app_version(app_version_path: Path) -> str:
    text = app_version_path.read_text(encoding="utf-8")
    m = _APP_VER_LINE_RE.search(text)
    if not m:
        raise ValueError(f"未在 {app_version_path} 中找到 APP_VERSION = \"X.Y.Z\" 定义")
    return m.group(2)


def write_app_version(app_version_path: Path, new_version: str) -> None:
    parse_xyz(new_version)
    text = app_version_path.read_text(encoding="utf-8")
    new_text, count = _APP_VER_LINE_RE.subn(rf"\g<1>{new_version}\g<3>", text, count=1)
    if count != 1:
        raise ValueError(f"更新 {app_version_path} 失败：未匹配 APP_VERSION 行")
    app_version_path.write_text(new_text, encoding="utf-8")


def sync_iss_version(iss_path: Path, new_version: str) -> bool:
    """同步更新 Inno Setup 脚本内的默认版本号，并确保保留 UTF-8 BOM。"""
    if not iss_path.is_file():
        return False
    parse_xyz(new_version)
    text = iss_path.read_text(encoding="utf-8-sig")
    new_text, count = _ISS_VER_LINE_RE.subn(rf"\g<1>{new_version}\g<3>", text, count=1)
    if count != 1:
        return False
    iss_path.write_text(new_text, encoding="utf-8-sig")
    return True


def bump_project_version(
    project_root: Path,
    bump: str = "patch",
    explicit: str = "",
    dry_run: bool = False,
) -> Tuple[str, str]:
    app_ver_file = project_root / "app_version.py"
    iss_candidates = [
        project_root / "installer" / "LowerLimbAssessApp.iss",
        project_root / "installer" / "SarcopeniaApp.iss",
    ]
    old_ver = read_app_version(app_ver_file)
    new_ver = compute_next_version(old_ver, bump=bump, explicit=explicit)
    if not dry_run and new_ver != old_ver:
        write_app_version(app_ver_file, new_ver)
        for iss_file in iss_candidates:
            sync_iss_version(iss_file, new_ver)
    return old_ver, new_ver


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="自动递增项目语义化版本号（默认 patch +1）")
    parser.add_argument("--root", default=".", help="项目根目录路径（默认当前目录）")
    parser.add_argument("--bump", default="patch", choices=("patch", "minor", "major", "none"), help="版本号递增级别")
    parser.add_argument("--set", dest="explicit", default="", help="显式指定目标版本号（如 2.1.0）")
    parser.add_argument("--dry-run", action="store_true", help="仅预览变更，不写入文件")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    old_ver, new_ver = bump_project_version(root, bump=args.bump, explicit=args.explicit, dry_run=args.dry_run)
    print(f"OLD_VERSION={old_ver}")
    print(f"NEW_VERSION={new_ver}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
