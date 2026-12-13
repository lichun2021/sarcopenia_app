#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
商业化桌面端安全与校验工具模块（纯标准库，零外部依赖）：
  - 文件名净化（防非法字符、路径穿越、Windows 保留设备名 CON/NUL/COM1 等）
  - 报告打开路径扩展名白名单校验（阻断 .exe/.bat/.vbs/.lnk 任意执行）
  - SVG 颜色属性白名单校验（阻断属性注入）
  - 患者表单字段边界与格式校验（长度、控制字符、有限浮点、手机号）
  - 敏感日志脱敏（手机号/身份证号掩码）
  - 报告完整性 SHA-256 校验指纹计算
  - 磁盘空间检查与 Windows 私有数据目录权限收紧
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, Optional, Tuple


WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
})

ALLOWED_REPORT_EXTENSIONS = frozenset({".pdf", ".html", ".htm", ".png"})

_ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_CONTROL_CHARS_INLINE_RE = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_CHARS_MULTILINE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_PHONE_RE = re.compile(r"^[0-9+\-\s()]{5,24}$")
_MOBILE_MASK_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_IDCARD_MASK_RE = re.compile(r"(?<!\d)(\d{4})\d{10}(\d{3}[0-9Xx])(?!\d)")


def sanitize_filename(raw_name: Any, default: str = "患者", max_len: int = 48) -> str:
    """将用户输入安全净化为合法 Windows 文件名片段，拦截保留设备名与路径穿越。"""
    text = str(raw_name if raw_name is not None else "")
    cleaned = _ILLEGAL_FILENAME_RE.sub("_", text)
    cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned or not cleaned.strip(" ._"):
        return default
    cleaned = cleaned[:max(1, int(max_len))].rstrip(" .")
    if not cleaned or not cleaned.strip(" ._"):
        return default
    stem = cleaned.split(".", 1)[0].upper()
    if stem in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"[:max(1, int(max_len))]
    return cleaned or default


def validate_hex_color(color: Any, default: str = "#e0e0e0") -> str:
    """严格校验 SVG 颜色属性为合法 #RGB / #RGBA / #RRGGBB / #RRGGBBAA，防止属性注入。"""
    if isinstance(color, str):
        candidate = color.strip()
        if _HEX_COLOR_RE.match(candidate):
            return candidate
    return default


def validate_openable_report_path(file_path: str | Path) -> Path:
    """校验待调用系统默认程序打开的本地报告路径，严格拦截可执行/脚本文件。"""
    if not file_path or not str(file_path).strip():
        raise FileNotFoundError("报告文件路径为空")
    path = Path(file_path).resolve()
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"报告文件不存在：\n{path}")
    suffix = path.suffix.lower()
    if suffix not in ALLOWED_REPORT_EXTENSIONS:
        raise ValueError(
            f"安全拦截：禁止打开非报告格式文件（{suffix or '无扩展名'}）。"
            f"仅允许打开 {', '.join(sorted(ALLOWED_REPORT_EXTENSIONS))} 文件。"
        )
    return path


def clean_inline_text(value: Any) -> str:
    return _CONTROL_CHARS_INLINE_RE.sub("", str(value if value is not None else "")).strip()


def clean_multiline_text(value: Any) -> str:
    return _CONTROL_CHARS_MULTILINE_RE.sub("", str(value if value is not None else "")).strip()


def validate_patient_form(
    name: Any,
    gender: Any,
    age_raw: Any,
    height_raw: Any = "",
    weight_raw: Any = "",
    phone_raw: Any = "",
    notes_raw: Any = "",
    population_type: Any = "FRAIL",
    surgery_type_raw: Any = "",
    affected_side_raw: Any = "",
    post_op_days_raw: Any = "",
) -> Dict[str, Any]:
    """校验并清洗患者档案表单输入（含 V2.0 评估分型与术后必填项），返回规范化字典，不合法时抛出 ValueError。"""
    from assessment_protocol import (
        AFFECTED_SIDE_LABELS,
        POP_POST_OP,
        POPULATION_BY_LABEL,
        POPULATION_LABELS,
    )

    clean_name = clean_inline_text(name)
    if not clean_name:
        raise ValueError("请输入受试者姓名")
    if len(clean_name) > 32:
        raise ValueError("受试者姓名不能超过 32 个字符")

    clean_gender = clean_inline_text(gender)
    if clean_gender not in ("男", "女"):
        raise ValueError("性别必须为“男”或“女”")

    try:
        age_text = clean_inline_text(age_raw)
        age = int(age_text)
        if not (1 <= age <= 120):
            raise ValueError
    except ValueError:
        raise ValueError("请输入 1-120 之间的有效年龄")

    raw_pop = clean_inline_text(population_type)
    if raw_pop in POPULATION_LABELS:
        clean_pop = raw_pop
    elif raw_pop in POPULATION_BY_LABEL:
        clean_pop = POPULATION_BY_LABEL[raw_pop]
    else:
        raise ValueError("请选择有效的评估分型（活力型/衰弱前期型/衰弱型/功能受限型/术后人群）")

    def _opt_float(raw: Any, lo: float, hi: float, label: str) -> Optional[float]:
        txt = clean_inline_text(raw)
        if not txt:
            return None
        try:
            val = float(txt)
        except ValueError:
            raise ValueError(f"{label}格式不正确，请输入有效数字")
        if not math.isfinite(val) or not (lo <= val <= hi):
            raise ValueError(f"{label}应在 {lo:g}-{hi:g} 之间")
        return round(val, 2)

    height = _opt_float(height_raw, 50.0, 250.0, "身高")
    weight = _opt_float(weight_raw, 10.0, 300.0, "体重")

    clean_phone = clean_inline_text(phone_raw)
    if clean_phone:
        if len(clean_phone) > 24 or not _PHONE_RE.match(clean_phone):
            raise ValueError("联系电话格式不正确（限 5-24 位数字及 + - 空格 括号）")
    else:
        clean_phone = None

    clean_surgery = clean_inline_text(surgery_type_raw)
    raw_side = clean_inline_text(affected_side_raw)
    side_by_label = {v: k for k, v in AFFECTED_SIDE_LABELS.items()}
    clean_side: Optional[str] = None
    if raw_side in AFFECTED_SIDE_LABELS:
        clean_side = raw_side
    elif raw_side in side_by_label:
        clean_side = side_by_label[raw_side]

    days_txt = clean_inline_text(post_op_days_raw)
    clean_days: Optional[int] = None
    if days_txt:
        try:
            clean_days = int(days_txt)
            if not (0 <= clean_days <= 3650):
                raise ValueError
        except ValueError:
            raise ValueError("术后天数应为 0-3650 之间的整数")

    if clean_pop == POP_POST_OP:
        if not clean_surgery:
            raise ValueError("术后人群必须填写手术类型（如全膝关节置换、髋关节置换、股骨颈骨折内固定等）")
        if len(clean_surgery) > 64:
            raise ValueError("手术类型不能超过 64 个字符")
        if clean_side is None:
            raise ValueError("术后人群必须选择患侧（左侧/右侧/双侧）")
        if clean_days is None:
            raise ValueError("术后人群必须填写术后天数")
    else:
        clean_surgery = clean_surgery or None

    clean_notes = clean_multiline_text(notes_raw)
    if len(clean_notes) > 500:
        raise ValueError("临床备注不能超过 500 个字符")
    if not clean_notes:
        clean_notes = None

    return {
        "name": clean_name,
        "gender": clean_gender,
        "age": age,
        "height": height,
        "weight": weight,
        "phone": clean_phone,
        "notes": clean_notes,
        "population_type": clean_pop,
        "surgery_type": clean_surgery,
        "affected_side": clean_side,
        "post_op_days": clean_days,
    }


def mask_sensitive_text(text: str) -> str:
    """对日志中的手机号与身份证号进行脱敏掩码。"""
    if not text:
        return text
    masked = _MOBILE_MASK_RE.sub(r"\1****\2", str(text))
    masked = _IDCARD_MASK_RE.sub(r"\1**********\2", masked)
    return masked


def check_disk_free_mb(directory: str | Path, min_free_mb: float = 100.0) -> Tuple[bool, float]:
    """检查目标目录所在磁盘剩余空间（MB）。返回 (是否充足, 剩余MB)。"""
    target = Path(directory).resolve()
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    free_mb = usage.free / (1024.0 * 1024.0)
    return free_mb >= float(min_free_mb), round(free_mb, 1)


def compute_report_integrity_code(report_data: Dict[str, Any]) -> str:
    """基于受试者基本信息与核心评估结果计算完整 64 位大写 SHA-256 报告校验指纹（D8）。"""
    patient = report_data.get("patient") or {}
    session = report_data.get("session") or {}
    raw_total = report_data.get("total_score")
    payload = {
        "patient_name": str(patient.get("name") or ""),
        "patient_gender": str(patient.get("gender") or ""),
        "patient_age": patient.get("age"),
        "population_type": str(session.get("population_type") or patient.get("population_type") or ""),
        "session_code": str(session.get("session_code") or ""),
        "visit_number": session.get("visit_number"),
        "created_time": str(session.get("created_time") or "")[:19],
        "evaluation_complete": bool(report_data.get("evaluation_complete", raw_total is not None)),
        "total_score": round(float(raw_total), 2) if raw_total is not None else None,
        "dimensions": {
            k: round(float((v or {}).get("score") or 0.0), 2)
            for k, v in sorted((report_data.get("dimensions") or {}).items())
        },
        "compared_label": str(report_data.get("compared_label") or ""),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest().upper()


def restrict_directory_to_current_user(directory: str | Path) -> bool:
    """在 Windows 下将私有数据目录 ACL 收紧为仅当前用户 + SYSTEM + Administrators 可访问。"""
    if sys.platform != "win32":
        return False
    target = Path(directory).resolve()
    if not target.is_dir():
        return False
    username = os.environ.get("USERNAME")
    if not username:
        return False
    domain = os.environ.get("USERDOMAIN")
    principal = f"{domain}\\{username}" if domain else username
    try:
        proc = subprocess.run(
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
        return proc.returncode == 0
    except Exception:
        return False
