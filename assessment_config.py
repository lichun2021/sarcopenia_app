#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 参考值与分型协议参数运行时配置管理（纯标准库 JSON 持久化）。

支持：
  - 将 NORMAL_REFERENCES 与 DEFAULT_POPULATION_PROTOCOLS 导出为可配置 JSON
  - 通过 UI 设置弹窗按年龄段/临床要求灵活修改并一键恢复 V2.0 默认值
  - 线程安全读写，不依赖第三方配置库
"""

from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path
import threading
from typing import Any, Dict, Optional

from assessment_protocol import (
    ACTION_ORDER,
    DEFAULT_POPULATION_PROTOCOLS,
    NORMAL_REFERENCES,
    NormalReference,
    POPULATION_ORDER,
    PopulationActionRule,
    normalize_population_type,
    normalize_support_mode,
)

DEFAULT_SETTINGS_FILENAME = "assessment_settings.json"
_LOCK = threading.RLock()


def get_settings_file_path(config_path: Optional[str | Path] = None) -> Path:
    if config_path is not None:
        return Path(config_path)
    return (Path.cwd() / DEFAULT_SETTINGS_FILENAME).resolve()


def _serialize_defaults() -> Dict[str, Any]:
    refs: Dict[str, Any] = {}
    for key, ref in NORMAL_REFERENCES.items():
        refs[key] = {
            "low": ref.low,
            "high": ref.high,
            "ref_line": ref.ref_line,
            "display_text": ref.display_text,
            "source_note": ref.source_note,
            "is_provisional": ref.is_provisional,
        }

    protocols: Dict[str, Any] = {}
    for pop in POPULATION_ORDER:
        protocols[pop] = {}
        for act in ACTION_ORDER:
            r = DEFAULT_POPULATION_PROTOCOLS[pop][act]
            protocols[pop][act] = {
                "enabled": r.enabled,
                "default_support": r.default_support,
                "trials": r.trials,
                "target_reps": r.target_reps,
                "duration_sec": r.duration_sec,
                "min_finish_sec": r.min_finish_sec,
                "rest_sec": r.rest_sec,
                "allow_assisted_baseline": r.allow_assisted_baseline,
            }
    options: Dict[str, Any] = {
        "show_experimental_fall_risk": False,     # N17：试验性跌倒风险评分默认隐藏，可在设置中开启（开启后亦不给等级）
        "rate_stepping_with_walk_ref": False,     # N13：原地踏步步频/支撑相/摆动相借用行走参考值，默认仅展示数值不作评级
        "last_operator_name": "",                 # N14：记忆上次正式评估操作人员姓名
    }
    return {"version": 2, "references": refs, "protocols": protocols, "options": options}


def load_raw_settings(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    defaults = _serialize_defaults()
    path = get_settings_file_path(config_path)
    with _LOCK:
        if not path.is_file():
            return defaults
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return defaults

    if not isinstance(loaded, dict):
        return defaults

    raw_refs = loaded.get("references") or {}
    if isinstance(raw_refs, dict):
        for k, v in raw_refs.items():
            if k in defaults["references"] and isinstance(v, dict):
                defaults["references"][k].update(v)

    raw_protos = loaded.get("protocols") or {}
    if isinstance(raw_protos, dict):
        for pop in POPULATION_ORDER:
            if isinstance(raw_protos.get(pop), dict):
                for act in ACTION_ORDER:
                    if isinstance(raw_protos[pop].get(act), dict):
                        defaults["protocols"][pop][act].update(raw_protos[pop][act])

    raw_opts = loaded.get("options") or {}
    if isinstance(raw_opts, dict):
        defaults["options"].update(raw_opts)

    return defaults


def _validate_raw_settings(data: Dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("配置根对象必须为字典")
    refs = data.get("references")
    if isinstance(refs, dict):
        for k, cfg in refs.items():
            if not isinstance(cfg, dict):
                continue
            lo = cfg.get("low")
            hi = cfg.get("high")
            lo_f = None
            hi_f = None
            if lo is not None and lo != "":
                lo_f = float(lo)
                if not math.isfinite(lo_f) or lo_f < 0.0:
                    raise ValueError(f"参考值 {k} 下限无效：{lo}")
            if hi is not None and hi != "":
                hi_f = float(hi)
                if not math.isfinite(hi_f) or hi_f < 0.0:
                    raise ValueError(f"参考值 {k} 上限无效：{hi}")
            if lo_f is not None and hi_f is not None and lo_f > hi_f:
                raise ValueError(f"参考值 {k} 下限 ({lo_f}) 不得大于上限 ({hi_f})")


def save_raw_settings(data: Dict[str, Any], config_path: Optional[str | Path] = None) -> Path:
    _validate_raw_settings(data)
    path = get_settings_file_path(config_path)
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def reset_runtime_settings(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    defaults = _serialize_defaults()
    save_raw_settings(defaults, config_path=config_path)
    return defaults


def _auto_display_text(ref: NormalReference, low: Optional[float], high: Optional[float]) -> str:
    if ref.direction == "lower" and high is not None:
        if ref.key == "sts_total_time":
            return f"< {high:.1f}"
        if ref.key == "support_ratio_none":
            return f"≤ {high:.1f}（期望接近 0%）"
        if ref.key == "avg_support_ratio":
            return f"≤ {high:.1f}（不扶期望接近0%）"
        return f"≤ {high:.1f}"
    if ref.direction == "higher" and low is not None:
        return f"≥ {low:.1f}"
    if ref.direction in ("range", "target_50") and low is not None and high is not None:
        return f"{low:.1f} ~ {high:.1f}"
    return ref.display_text


def _safe_opt_float(val: Any, fallback: Optional[float]) -> Optional[float]:
    if val is None or val == "":
        return fallback
    try:
        f = float(val)
        return f if math.isfinite(f) and f >= 0.0 else fallback
    except (ValueError, TypeError):
        return fallback


def get_runtime_references(config_path: Optional[str | Path] = None) -> Dict[str, NormalReference]:
    raw = load_raw_settings(config_path)["references"]
    out: Dict[str, NormalReference] = {}
    for key, base in NORMAL_REFERENCES.items():
        cfg = raw.get(key) or {}
        low_f = _safe_opt_float(cfg.get("low", base.low), base.low)
        high_f = _safe_opt_float(cfg.get("high", base.high), base.high)
        if low_f is not None and high_f is not None and low_f > high_f:
            low_f, high_f = base.low, base.high
        ref_line = _safe_opt_float(cfg.get("ref_line", base.ref_line), base.ref_line)
        ref_line_val = base.ref_line if ref_line is None else ref_line
        disp = str(cfg.get("display_text") or _auto_display_text(base, low_f, high_f))
        if (low_f != base.low or high_f != base.high) and disp == base.display_text:
            disp = _auto_display_text(base, low_f, high_f)
        out[key] = replace(
            base,
            low=low_f,
            high=high_f,
            ref_line=ref_line_val,
            display_text=disp,
            source_note=str(cfg.get("source_note") or base.source_note),
            is_provisional=bool(cfg.get("is_provisional", base.is_provisional)),
        )
    return out


def get_runtime_protocol(
    population_type: str,
    config_path: Optional[str | Path] = None,
) -> Dict[str, PopulationActionRule]:
    pop = normalize_population_type(population_type)
    raw = load_raw_settings(config_path)["protocols"][pop]
    base_map = DEFAULT_POPULATION_PROTOCOLS[pop]
    out: Dict[str, PopulationActionRule] = {}
    for act in ACTION_ORDER:
        base = base_map[act]
        cfg = raw.get(act) or {}
        out[act] = PopulationActionRule(
            enabled=bool(cfg.get("enabled", base.enabled)),
            default_support=normalize_support_mode(act, cfg.get("default_support", base.default_support)),
            trials=max(1, min(5, int(cfg.get("trials", base.trials)))),
            target_reps=max(0, int(cfg.get("target_reps", base.target_reps))),
            duration_sec=max(0, int(cfg.get("duration_sec", base.duration_sec))),
            min_finish_sec=max(1, int(cfg.get("min_finish_sec", base.min_finish_sec))),
            rest_sec=max(0, min(300, int(cfg.get("rest_sec", base.rest_sec)))),
            allow_assisted_baseline=bool(cfg.get("allow_assisted_baseline", base.allow_assisted_baseline)),
        )
    return out


def get_runtime_options(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    """读取报告与显示运行时选项（N13 / N14 / N17）。"""
    raw = load_raw_settings(config_path).get("options") or {}
    return {
        "show_experimental_fall_risk": bool(raw.get("show_experimental_fall_risk", False)),
        "rate_stepping_with_walk_ref": bool(raw.get("rate_stepping_with_walk_ref", False)),
        "last_operator_name": str(raw.get("last_operator_name") or "").strip(),
    }


def save_last_operator_name(operator_name: str, config_path: Optional[str | Path] = None) -> None:
    """持久化最近一次有效操作员姓名（N14）。"""
    name = str(operator_name or "").strip()
    if not name or name in ("系统核验", "未填写"):
        return
    data = load_raw_settings(config_path)
    data.setdefault("options", {})["last_operator_name"] = name[:32]
    save_raw_settings(data, config_path=config_path)
