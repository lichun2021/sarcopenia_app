#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 双标准灵活对比与规则触发训练建议引擎：
  - 标准一：参考值对照（实时读取运行时可配置参考值，区分文献来源与暂定参考值）
  - 标准二：个人历史对比基准（第 1 次评估仅对照参考值；第 2 次及以后默认对比上一次有效评估，支持切换首次 T0 或任意历史次）
  - 统一全报告等级体系：良好 / 待改善 / 偏弱 / 未评估（+ 不适用 / 采集无效；静立标定仅标定完成/异常，不做风险评级）
  - 严格规则触发训练建议（无诊断/处方/营养建议，仅针对实际存在偏离的已测指标触发）
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from assessment_config import get_runtime_options, get_runtime_references
from assessment_protocol import (
    ACTION_HEEL_RAISE,
    ACTION_QUIET_STAND,
    ACTION_SINGLE_LEG,
    ACTION_SIT_TO_STAND,
    ACTION_STATUS_LABELS,
    ACTION_STEPPING,
    AFFECTED_LEFT,
    AFFECTED_RIGHT,
    AFFECTED_SIDE_LABELS,
    NormalReference,
    POP_POST_OP,
    SCORABLE_STATUSES,
    SIDE_LEFT,
    SIDE_RIGHT,
    STATUS_ATTEMPTED_INCOMPLETE,
    STATUS_COMPLETED,
    STATUS_INVALID,
    STATUS_NOT_APPLICABLE,
    STATUS_SKIPPED,
    format_reference_display,
    get_population_label,
    is_unassisted_support,
    normalize_population_type,
    score_tier_style,
    support_category,
    support_label,
)


def score_label_cn(tier: str) -> str:
    """全报告统一等级标签（C4）。"""
    return {
        "good": "良好",
        "moderate": "待改善",
        "weak": "偏弱",
        "missing": "未评估",
        "not_applicable": "不适用",
        "invalid": "采集无效",
    }.get(tier, "未评估")


def _status_to_tier(status: Optional[str]) -> Tuple[str, str]:
    """将非计分动作状态转换为统一标签与 CSS 类。"""
    if status == STATUS_NOT_APPLICABLE:
        return "不适用", "status-missing"
    if status == STATUS_INVALID:
        return "采集无效", "abnormal-value"
    return "未评估", "status-missing"


def _status_exec_css(status_code: Optional[str], truncated: bool = False) -> str:
    """
    N15：状态列采用统一中性配色，与“评级”列红/黄/绿解耦：
      - 已完成 -> exec-done（深灰中性）
      - 尝试未完成 / 手动终止 -> exec-partial（蓝灰中性）
      - 采集无效 -> abnormal-value（仅采集质量失败标红）
      - 跳过 / 不适用 / 待采集 -> status-missing（灰色斜体）
    """
    if truncated:
        return "exec-partial"
    if status_code == STATUS_COMPLETED:
        return "exec-done"
    if status_code == STATUS_ATTEMPTED_INCOMPLETE:
        return "exec-partial"
    if status_code == STATUS_INVALID:
        return "abnormal-value"
    return "status-missing"


def _eval_normal_status(
    value: Optional[float],
    ref: NormalReference,
    action_status: Optional[str] = None,
) -> Tuple[str, str]:
    """返回统一等级中文与 CSS 类名（良好 / 待改善 / 偏弱 / 未评估 / 不适用 / 采集无效）。"""
    if action_status in (STATUS_NOT_APPLICABLE, STATUS_INVALID, STATUS_SKIPPED) and value is None:
        return _status_to_tier(action_status)
    if value is None:
        return "未评估", "status-missing"

    if ref.direction == "lower":
        lim = float(ref.high if ref.high is not None else ref.ref_line)
        if value <= lim:
            return "良好", "status-normal"
        if value <= lim * 1.25:
            return "待改善", "status-warning"
        return "偏弱", "abnormal-value"

    if ref.direction == "higher":
        lim = float(ref.low if ref.low is not None else ref.ref_line)
        if value >= lim:
            return "良好", "status-normal"
        if value >= lim * 0.75:
            return "待改善", "status-warning"
        return "偏弱", "abnormal-value"

    if ref.direction in ("range", "target_50"):
        lo = float(ref.low if ref.low is not None else 45.0)
        hi = float(ref.high if ref.high is not None else 55.0)
        if lo <= value <= hi:
            return "良好", "status-normal"
        margin = max((hi - lo) * 0.5, 5.0)
        if (lo - margin) <= value <= (hi + margin):
            return "待改善", "status-warning"
        return "偏弱", "abnormal-value"

    return "良好", "normal-value"


def _eval_baseline_change(
    current: Optional[float],
    baseline: Optional[float],
    ref: NormalReference,
    action_status: Optional[str] = None,
) -> Dict[str, Any]:
    """对比个人历史基准，返回变化量、正向改善率、箭头与状态标签。"""
    if action_status == STATUS_NOT_APPLICABLE:
        return {"text": "不适用", "arrow": "", "css_class": "status-missing", "status": "not_applicable"}
    if action_status == STATUS_INVALID and current is None:
        return {"text": "采集无效", "arrow": "", "css_class": "abnormal-value", "status": "invalid"}
    if current is None and baseline is None:
        return {"text": "均未评估", "arrow": "", "css_class": "status-missing", "status": "missing"}
    if current is None:
        return {"text": "本次未评估", "arrow": "", "css_class": "status-missing", "status": "missing"}
    if baseline is None:
        return {"text": "首次实测", "arrow": "", "css_class": "status-normal", "status": "new"}

    delta = current - baseline
    if ref.direction == "lower":
        scale = max(abs(baseline), float(ref.high or 10.0), 1.0)
        improve_pct = ((baseline - current) / scale) * 100.0
    elif ref.direction == "higher":
        scale = max(abs(baseline), float(ref.low or 5.0), 1.0)
        improve_pct = ((current - baseline) / scale) * 100.0
    elif ref.direction == "target_50":
        old_err = abs(baseline - 50.0)
        new_err = abs(current - 50.0)
        if old_err <= 1.0 and new_err <= 1.0:
            improve_pct = 0.0
        else:
            improve_pct = ((old_err - new_err) / max(old_err, 5.0)) * 100.0
    else:
        lo = float(ref.low or 0.0)
        hi = float(ref.high or 0.0)
        center = 0.5 * (lo + hi)
        old_err = 0.0 if (lo <= baseline <= hi) else abs(baseline - center)
        new_err = 0.0 if (lo <= current <= hi) else abs(current - center)
        if old_err == 0.0 and new_err == 0.0:
            improve_pct = 0.0
        else:
            improve_pct = ((old_err - new_err) / max(old_err, 10.0)) * 100.0

    sign = "+" if delta > 0 else ""
    delta_str = f"{sign}{delta:.1f}"

    cur_norm, _ = _eval_normal_status(current, ref)
    base_norm, _ = _eval_normal_status(baseline, ref)
    if (
        improve_pct < -5.0
        and cur_norm == "良好"
        and base_norm == "良好"
        and ref.direction == "lower"
        and abs(delta) <= max(2.5, float(ref.high or 10.0) * 0.25)
    ):
        return {
            "text": f"{delta_str}（维持良好 →）",
            "arrow": "→",
            "css_class": "status-normal",
            "status": "stable",
            "delta": round(delta, 2),
            "improve_pct": round(improve_pct, 1),
        }

    if improve_pct >= 15.0:
        return {
            "text": f"{delta_str}（明显改善 ↑）",
            "arrow": "↑",
            "css_class": "status-normal",
            "status": "improved_major",
            "delta": round(delta, 2),
            "improve_pct": round(improve_pct, 1),
        }
    if improve_pct >= 5.0:
        return {
            "text": f"{delta_str}（稳步改善 ↗）",
            "arrow": "↗",
            "css_class": "status-normal",
            "status": "improved",
            "delta": round(delta, 2),
            "improve_pct": round(improve_pct, 1),
        }
    if improve_pct > -5.0:
        return {
            "text": f"{delta_str}（基本持平 →）",
            "arrow": "→",
            "css_class": "normal-value",
            "status": "stable",
            "delta": round(delta, 2),
            "improve_pct": round(improve_pct, 1),
        }
    return {
        "text": f"{delta_str}（略有回落 ↓）",
        "arrow": "↓",
        "css_class": "abnormal-value",
        "status": "declined",
        "delta": round(delta, 2),
        "improve_pct": round(improve_pct, 1),
    }


def _extract_flat_metrics(eval_result: Dict[str, Any]) -> Dict[str, Optional[float]]:
    am = eval_result.get("action_metrics") or {}
    sts = am.get("sit_to_stand") or {}
    hr = am.get("heel_raise") or {}
    sls = am.get("single_leg") or {}
    step = am.get("stepping") or {}
    sts_has_reps = bool(sts.get("performed")) and int(sts.get("completed_reps") or 0) > 0
    hr_has_reps = bool(hr.get("performed")) and int(hr.get("attempted_reps") or 0) > 0
    step_has_steps = bool(step.get("performed")) and int(step.get("step_count") or 0) >= 2
    return {
        "total_score": eval_result.get("total_score"),
        "sts_total_time": sts.get("total_time_sec") if sts_has_reps else None,
        "sts_left_ratio": sts.get("left_load_ratio") if sts_has_reps else None,
        "hr_completion_rate": hr.get("completion_rate_pct") if hr.get("performed") else None,
        "hr_rhythm_cv": hr.get("rhythm_cv_pct") if hr_has_reps else None,
        "hr_forefoot_left_ratio": hr.get("forefoot_left_ratio") if hr_has_reps else None,
        "hr_fatigue_drop": hr.get("fatigue_drop_pct") if hr_has_reps else None,
        "sls_best_left": sls.get("best_left_sec") if sls.get("left_performed") else None,
        "sls_best_right": sls.get("best_right_sec") if sls.get("right_performed") else None,
        "sls_best_mean": sls.get("best_mean_sec") if sls.get("performed") else None,
        "sls_symmetry_ratio": sls.get("symmetry_ratio_pct") if (sls.get("left_performed") and sls.get("right_performed")) else None,
        "step_cadence": step.get("cadence_spm") if step.get("performed") else None,
        "step_double_support_pct": step.get("double_support_pct") if step_has_steps else None,
        "step_symmetry_error": step.get("symmetry_error_pct") if step_has_steps else None,
        "step_rhythm_cv": step.get("rhythm_cv_pct") if step_has_steps else None,
        "avg_support_ratio": am.get("avg_support_ratio_pct"),
    }


def _extract_flat_from_session_record(session: Dict[str, Any]) -> Dict[str, Optional[float]]:
    return _extract_flat_metrics({
        "total_score": session.get("total_score"),
        "action_metrics": session.get("action_metrics") or {},
    })


def _side_label(side_code: str, is_post_op: bool, affected_side: Optional[str]) -> str:
    """术后人群动态将左/右标注为 患侧/健侧（模块 4）。"""
    aff = str(affected_side or "").upper()
    if is_post_op and aff == AFFECTED_LEFT:
        return "患侧(左)" if side_code == SIDE_LEFT else "健侧(右)"
    if is_post_op and aff == AFFECTED_RIGHT:
        return "健侧(左)" if side_code == SIDE_LEFT else "患侧(右)"
    return "左" if side_code == SIDE_LEFT else "右"


def _compute_actual_sample_rate(
    trials: List[Dict[str, Any]],
    am: Dict[str, Any],
) -> float:
    """汇总本次有效试次的实测采样率（D1 / F3），优先取信号分析实测值而非数据库默认 45.0。"""
    rates: List[float] = []
    quiet = am.get("quiet_stand") or {}
    if quiet.get("sample_rate_hz") and float(quiet["sample_rate_hz"]) > 5.0:
        rates.append(float(quiet["sample_rate_hz"]))
    for key in ("sit_to_stand", "heel_raise", "single_leg", "stepping"):
        agg = am.get(key) or {}
        for tm in agg.get("trials") or []:
            r = tm.get("sample_rate_hz")
            if r and float(r) > 5.0:
                rates.append(float(r))
    if not rates:
        for t in trials:
            if t.get("status") not in SCORABLE_STATUSES:
                continue
            tm = t.get("trial_metrics") or {}
            r = tm.get("sample_rate_hz") or t.get("sample_rate_hz")
            if r and float(r) > 5.0:
                rates.append(float(r))
    return round(float(np.median(rates)), 1) if rates else 45.0


def _collect_support_modes_for_action(
    trials: List[Dict[str, Any]],
    action_code: str,
    fallback_mode: Optional[str] = None,
) -> str:
    modes: List[str] = []
    for t in trials:
        if t.get("action_code") == action_code and t.get("status") in SCORABLE_STATUSES:
            lbl = support_label(t.get("support_mode"))
            if lbl not in modes:
                modes.append(lbl)
    if not modes and fallback_mode:
        modes.append(support_label(fallback_mode))
    return " / ".join(modes) if modes else "--"


def _build_action_overview_rows(
    trials: List[Dict[str, Any]],
    am: Dict[str, Any],
    dims: Dict[str, Dict[str, Any]],
    refs: Dict[str, NormalReference],
    sls_cap_sec: int,
) -> List[Dict[str, Any]]:
    """模块 3：四大功能动作完成状态、支撑方式、试次遍数与汇总取值规则总览（N5 / N7 / N10 / N15）。"""
    sts = am.get("sit_to_stand") or {}
    hr = am.get("heel_raise") or {}
    sls = am.get("single_leg") or {}
    step = am.get("stepping") or {}

    def _cnt_text(code: str, agg: Dict[str, Any]) -> str:
        raw = [t for t in trials if t.get("action_code") == code]
        valid = [t for t in raw if t.get("status") in SCORABLE_STATUSES]
        if raw:
            return f"有效 {len(valid)} / 计划 {len(raw)}"
        tc = int(agg.get("trial_count") or (1 if agg.get("performed") else 0))
        pc = int(agg.get("planned_trial_count") or tc)
        if pc > tc:
            return f"有效 {tc} / 计划 {pc}"
        return f"有效 {tc} 次" if tc else "0 次"

    def _single_item_tier(code: str, agg: Dict[str, Any]) -> Tuple[str, str]:
        """N10：表 1.1 评级采用单项实测口径，与表 2.1/2.2 和人形图保持一致；模块三另行标示“维度评级”。"""
        st = agg.get("status", STATUS_SKIPPED)
        if not agg.get("performed"):
            return _status_to_tier(st)
        if code == ACTION_SIT_TO_STAND:
            reps = int(agg.get("completed_reps") or 0)
            target = int(agg.get("target_reps") or 5)
            if reps < target:
                return ("偏弱", "abnormal-value") if reps <= 2 else ("待改善", "status-warning")
            return _eval_normal_status(agg.get("total_time_sec"), refs["sts_total_time"], action_status=st)
        if code == ACTION_HEEL_RAISE:
            return _eval_normal_status(agg.get("completion_rate_pct"), refs["hr_completion_rate"], action_status=st)
        if code == ACTION_SINGLE_LEG:
            l_perf = bool(agg.get("left_performed"))
            r_perf = bool(agg.get("right_performed"))
            l_trunc = bool(agg.get("left_truncated_early"))
            r_trunc = bool(agg.get("right_truncated_early"))
            # 全部已测侧均被手动提前终止 -> 未测满（不评级）
            non_trunc_vals: List[float] = []
            if l_perf and not l_trunc and agg.get("best_left_sec") is not None:
                non_trunc_vals.append(float(agg["best_left_sec"]))
            if r_perf and not r_trunc and agg.get("best_right_sec") is not None:
                non_trunc_vals.append(float(agg["best_right_sec"]))
            if not non_trunc_vals:
                return "未测满（不评级）", "status-missing"
            return _eval_normal_status(min(non_trunc_vals), refs["sls_best_left"], action_status=st)
        # 原地踏步：按双支撑相为主项（若步数<2则为偏弱）
        if int(agg.get("step_count") or 0) < 2:
            return "偏弱", "abnormal-value"
        return _eval_normal_status(agg.get("double_support_pct"), refs["step_double_support_pct"], action_status=st)

    specs = [
        (
            "坐站起立", ACTION_SIT_TO_STAND, sts, "遍",
            f"目标 {sts.get('target_reps', 5)} 次；多遍取较快一遍（优先完成次数最多）",
            _collect_support_modes_for_action(trials, ACTION_SIT_TO_STAND, sts.get("support_mode")),
        ),
        (
            "提踵", ACTION_HEEL_RAISE, hr, "组",
            f"目标 {hr.get('target_reps', 10)} 次/组（超额仅按前 {hr.get('target_reps', 10)} 次计）；两组分别显示，基础取较佳组",
            _collect_support_modes_for_action(trials, ACTION_HEEL_RAISE, hr.get("support_mode")),
        ),
        (
            "单腿站立", ACTION_SINGLE_LEG, sls, "次",
            f"单次上限 {sls_cap_sec}s；每侧取较长一次（提前手动终止标“未测满”）",
            _collect_support_modes_for_action(trials, ACTION_SINGLE_LEG, sls.get("support_mode")),
        ),
        (
            "原地踏步", ACTION_STEPPING, step, "遍",
            "多遍均有效时取两遍均值；总步数 = 左步数 + 右步数",
            _collect_support_modes_for_action(trials, ACTION_STEPPING, step.get("support_mode")),
        ),
    ]

    rows: List[Dict[str, Any]] = []
    for name, code, agg, unit_w, rule_txt, sup_txt in specs:
        st_code = agg.get("status", STATUS_SKIPPED)
        st_lbl = ACTION_STATUS_LABELS.get(st_code, "未评估")
        is_all_trunc = False
        if code == ACTION_SINGLE_LEG and agg.get("performed"):
            l_p = bool(agg.get("left_performed"))
            r_p = bool(agg.get("right_performed"))
            l_t = bool(agg.get("left_truncated_early"))
            r_t = bool(agg.get("right_truncated_early"))
            is_all_trunc = ((not l_p) or l_t) and ((not r_p) or r_t) and (l_p or r_p)
            if is_all_trunc:
                st_lbl = "手动终止（未测满）"
            elif (l_p and l_t) or (r_p and r_t):
                st_lbl = "已完成（部分未测满）"
        # N7：有效试次少于计划遍数时显式提示（如“已完成（1/2 遍）”）
        if st_code == STATUS_COMPLETED and not is_all_trunc and agg.get("under_planned"):
            tc = int(agg.get("trial_count") or 0)
            pc = int(agg.get("planned_trial_count") or 0)
            if pc > tc > 0:
                if "部分未测满" in st_lbl:
                    st_lbl = f"已完成（{tc}/{pc} {unit_w}，含未测满）"
                else:
                    st_lbl = f"已完成（{tc}/{pc} {unit_w}）"
        elif is_all_trunc and agg.get("under_planned"):
            tc = int(agg.get("trial_count") or 0)
            pc = int(agg.get("planned_trial_count") or 0)
            if pc > tc > 0:
                st_lbl = f"手动终止（{tc}/{pc} {unit_w}）"

        tier_lbl, tier_css = _single_item_tier(code, agg)
        rows.append({
            "action_name": name,
            "status_code": st_code,
            "status_label": st_lbl,
            "status_css": _status_exec_css(st_code, truncated=is_all_trunc),
            "support_mode": sup_txt if agg.get("performed") else "--",
            "trial_count_text": _cnt_text(code, agg),
            "aggregation_rule": rule_txt,
            "tier_label": tier_lbl,
            "css": tier_css,
        })
    return rows


def _build_trial_summary_rows(
    trials: List[Dict[str, Any]],
    am: Dict[str, Any],
    dims: Dict[str, Dict[str, Any]],
    refs: Dict[str, NormalReference],
    sls_cap_sec: int,
    baseline_assisted: bool,
) -> List[Dict[str, Any]]:
    """构建分项试次明细表（B4 每遍/每组单独显示；N1 未扶不计手扶比例；N2 错侧提示；N5 未测满不评级；N8 超次说明；N15 状态中性配色）。"""
    quiet = am.get("quiet_stand") or {}
    sts = am.get("sit_to_stand") or {}
    hr = am.get("heel_raise") or {}
    sls = am.get("single_leg") or {}
    step = am.get("stepping") or {}

    def _sup_ratio_txt(val: Optional[float], sup_mode: Optional[str]) -> str:
        # N1：未扶动作不计算手扶分担比例
        if is_unassisted_support(sup_mode):
            return ""
        if baseline_assisted:
            return "手扶比例: 轻扶基准不计"
        if val is None:
            return ""
        return f"手扶比例 {float(val):.1f}%（未标定）"

    if trials:
        analyzed_by_id: Dict[Any, Dict[str, Any]] = {}
        for key in ("sit_to_stand", "heel_raise", "single_leg", "stepping"):
            for item in (am.get(key) or {}).get("trials") or []:
                if item.get("trial_id") is not None:
                    analyzed_by_id[item["trial_id"]] = item

        rows: List[Dict[str, Any]] = []
        for t in trials:
            code = t.get("action_code", "")
            side = t.get("side", "BOTH")
            status = t.get("status", STATUS_SKIPPED)
            sup_mode = t.get("support_mode")
            tm = dict(t.get("trial_metrics") or {})
            if code == ACTION_QUIET_STAND and quiet.get("performed"):
                for k, v in quiet.items():
                    tm.setdefault(k, v)
            elif t.get("id") in analyzed_by_id:
                for k, v in analyzed_by_id[t["id"]].items():
                    tm.setdefault(k, v)
            dur = float(t.get("duration_sec") or tm.get("duration_sec") or 0.0)
            frames = int(t.get("frame_count") or tm.get("frame_count") or 0)
            sup_txt = "双手轻扶标定" if (code == ACTION_QUIET_STAND and baseline_assisted) else (
                "独立站立标定" if code == ACTION_QUIET_STAND else support_label(sup_mode)
            )

            if status not in SCORABLE_STATUSES:
                st_lbl = ACTION_STATUS_LABELS.get(status, "跳过")
                tier_lbl, css = _status_to_tier(status)
                note = str(t.get("notes") or "").strip()
                res_txt = f"{st_lbl}（不计分）" + (f"：{note}" if note else "")
                rows.append({
                    "name": t.get("label") or code,
                    "support_mode": "--" if status == STATUS_NOT_APPLICABLE else sup_txt,
                    "duration_frames": f"{dur:.1f}s / {frames}帧" if frames > 0 else "--",
                    "result": res_txt,
                    "tier_label": tier_lbl,
                    "status_text": st_lbl,
                    "status_css": _status_exec_css(status),
                    "css": css,
                })
                continue

            st_text = ACTION_STATUS_LABELS.get(status, "已完成")
            st_css = _status_exec_css(status)
            if code == ACTION_QUIET_STAND:
                bl = float(tm.get("baseline_total_load") or quiet.get("baseline_total_load") or 0.0)
                lr = float(tm.get("left_ratio") if tm.get("left_ratio") is not None else quiet.get("left_ratio", 50.0))
                rr = round(100.0 - lr, 1)
                ok_cal = bl > 50.0 and bool(tm.get("valid", True))
                res_txt = f"基准总负荷 {bl:.0f}（左 {lr:.1f}% / 右 {rr:.1f}%）"
                if baseline_assisted:
                    res_txt += "；已标双手轻扶，后续不计算手扶分担比例"
                rows.append({
                    "name": t.get("label") or "基准标定：静立称重",
                    "support_mode": sup_txt,
                    "duration_frames": f"{dur:.1f}s / {frames}帧",
                    "result": res_txt,
                    "tier_label": "基准标定",
                    "status_text": "标定完成" if ok_cal else "标定异常",
                    "status_css": "exec-done" if ok_cal else "abnormal-value",
                    "css": "status-normal" if ok_cal else "abnormal-value",
                })
                continue

            if code == ACTION_SIT_TO_STAND:
                reps = int(tm.get("completed_reps", sts.get("completed_reps", 0)))
                target = int(tm.get("target_reps", t.get("target_reps") or 5))
                sec = float(tm.get("total_time_sec", sts.get("total_time_sec", 0.0)))
                mean_rep = float(tm.get("mean_rep_time_sec", sts.get("mean_rep_time_sec", 0.0)))
                sr_txt = _sup_ratio_txt(tm.get("support_ratio_pct"), sup_mode)
                parts = [f"完成 {reps}/{target} 次", f"5次计时 {sec:.1f}s" if reps >= target else f"总耗时 {sec:.1f}s"]
                if reps > 0:
                    parts.append(f"单次均值 {mean_rep:.2f}s")
                if tm.get("started_standing_skipped"):
                    parts.append("已自动跳过起始站姿")
                if sr_txt:
                    parts.append(sr_txt)
                res_txt = "，".join(parts)
                if reps < target:
                    tier_lbl, css = ("偏弱", "abnormal-value") if reps <= 2 else ("待改善", "status-warning")
                else:
                    tier_lbl, css = _eval_normal_status(sec, refs["sts_total_time"], action_status=status)

            elif code == ACTION_HEEL_RAISE:
                ach = int(tm.get("achieved_reps", hr.get("achieved_reps", 0)))
                target = int(tm.get("target_reps", t.get("target_reps") or 10))
                total_att = int(tm.get("total_attempted_reps") or tm.get("attempted_reps") or ach)
                rate = float(tm.get("completion_rate_pct", hr.get("completion_rate_pct", 0.0)))
                rcv = float(tm.get("rhythm_cv_pct", 0.0))
                sr_txt = _sup_ratio_txt(tm.get("support_ratio_pct"), sup_mode)
                parts = [f"到位 {ach}/{target} 次（到位率 {rate:.0f}%）"]
                if total_att > target:
                    parts.append(f"实际完成 {total_att} 次，按前 {target} 次计分")
                if ach > 0:
                    parts.append(f"节律 CV {rcv:.1f}%")
                if sr_txt:
                    parts.append(sr_txt)
                res_txt = "，".join(parts)
                tier_lbl, css = _eval_normal_status(rate, refs["hr_completion_rate"], action_status=status)

            elif code == ACTION_SINGLE_LEG:
                hold = float(tm.get("hold_time_sec", (sls.get("best_left_sec") if side == SIDE_LEFT else sls.get("best_right_sec")) or 0.0))
                td = int(tm.get("touchdown_count", 0))
                ended = str(tm.get("ended_by") or "")
                trunc = bool(tm.get("truncated_early", False))
                wrong_side = bool(tm.get("wrong_side_detected", False))
                cap_i = int(t.get("target_duration_sec") or sls_cap_sec)
                sr_txt = _sup_ratio_txt(tm.get("support_ratio_pct"), sup_mode)
                if trunc:
                    st_text = "手动终止"
                    st_css = _status_exec_css(status, truncated=True)
                    parts = [f"保持 ≥{hold:.1f}s（未测满，上限 {cap_i}s）", f"触地 {td} 次"]
                    tier_lbl, css = "未测满（不评级）", "status-missing"
                else:
                    parts = [f"保持 {hold:.1f}s（上限 {cap_i}s）", f"触地 {td} 次"]
                    tier_lbl, css = _eval_normal_status(hold, refs["sls_best_left"], action_status=status)
                if ended:
                    parts.append(ended)
                if wrong_side:
                    parts.append("⚠ 实测承重侧与标注相反，请复核")
                if sr_txt:
                    parts.append(sr_txt)
                res_txt = "，".join(parts)

            else:
                cnt = int(tm.get("step_count", step.get("step_count", 0)))
                l_cnt = int(tm.get("left_step_count", step.get("left_step_count", 0)))
                r_cnt = int(tm.get("right_step_count", step.get("right_step_count", 0)))
                eff_d = float(tm.get("effective_duration_sec", step.get("effective_duration_sec", dur)))
                cad = float(tm.get("cadence_spm", step.get("cadence_spm", 0.0)))
                ds = float(tm.get("double_support_pct", step.get("double_support_pct", 0.0)))
                lss = float(tm.get("left_single_support_sec", step.get("left_single_support_sec", 0.0)))
                rss = float(tm.get("right_single_support_sec", step.get("right_single_support_sec", 0.0)))
                sr_txt = _sup_ratio_txt(tm.get("support_ratio_pct"), sup_mode)
                step_detail = f"{cnt} 步（左{l_cnt}/右{r_cnt}，有效 {eff_d:.1f}s）" if (l_cnt + r_cnt) == cnt and cnt > 0 else f"{cnt} 步"
                parts = [step_detail, f"步频 {cad:.1f} 步/分", f"双支撑 {ds:.1f}%"]
                if cnt >= 2:
                    parts.append(f"单足支撑 左{lss:.2f}s/右{rss:.2f}s")
                if sr_txt:
                    parts.append(sr_txt)
                res_txt = "，".join(parts)
                if cnt < 2:
                    tier_lbl, css = "偏弱", "abnormal-value"
                else:
                    tier_lbl, css = _eval_normal_status(ds, refs["step_double_support_pct"], action_status=status)

            rows.append({
                "name": t.get("label") or code,
                "support_mode": sup_txt,
                "duration_frames": f"{dur:.1f}s / {frames}帧",
                "result": res_txt,
                "tier_label": tier_lbl,
                "status_text": st_text,
                "status_css": st_css,
                "css": css,
            })
        return rows

    # 兼容未传入 trials 列表时的汇总兜底
    fallback_rows: List[Dict[str, Any]] = []
    if quiet.get("performed"):
        bl = float(quiet.get("baseline_total_load") or 0.0)
        lr = float(quiet.get("left_ratio") or 50.0)
        fallback_rows.append({
            "name": "基准标定：静立称重",
            "support_mode": "双手轻扶标定" if baseline_assisted else "独立站立标定",
            "duration_frames": "--",
            "result": f"基准总负荷 {bl:.0f}（左 {lr:.1f}% / 右 {100.0 - lr:.1f}%）",
            "tier_label": "基准标定",
            "status_text": "标定完成",
            "status_css": "exec-done",
            "css": "status-normal",
        })
    for name, agg, res_txt, ratio in (
        ("动作 1：坐站起立", sts, f"完成 {sts.get('completed_reps', 0)}/{sts.get('target_reps', 5)} 次，{sts.get('total_time_sec', 0):.1f}s" if sts.get("performed") else "未评估", dims["lower_limb_strength"]["ratio"]),
        ("动作 2：提踵", hr, f"到位率 {hr.get('completion_rate_pct', 0):.0f}%" if hr.get("performed") else "未评估", (float(hr.get("completion_rate_pct") or 0.0) / 100.0) if hr.get("performed") else 0.0),
        ("动作 3：单腿站立", sls, f"左 {sls.get('best_left_sec', 0):.1f}s / 右 {sls.get('best_right_sec', 0):.1f}s" if sls.get("performed") else "未评估", dims["static_balance"]["ratio"]),
        ("动作 4：原地踏步", step, f"步频 {step.get('cadence_spm', 0):.1f} 步/分，双支撑 {step.get('double_support_pct', 0):.1f}%" if step.get("performed") else "未评估", dims["dynamic_balance"]["ratio"]),
    ):
        st_code = agg.get("status", STATUS_SKIPPED)
        if agg.get("performed"):
            style = score_tier_style(ratio, missing=False)
            tier_lbl, css = style["tier_label"], style["css_class"]
        else:
            tier_lbl, css = _status_to_tier(st_code)
        fallback_rows.append({
            "name": name,
            "support_mode": support_label(agg.get("support_mode")) if agg.get("performed") else "--",
            "duration_frames": "--",
            "result": res_txt,
            "tier_label": tier_lbl,
            "status_text": ACTION_STATUS_LABELS.get(st_code, "未评估"),
            "status_css": _status_exec_css(st_code),
            "css": css,
        })
    return fallback_rows


def _fmt_range_eval(
    val: Optional[float],
    low: float,
    high: float,
    unit_fmt: str = "{:.1f}",
) -> Tuple[str, str, str]:
    """返回 (格式化数值含箭头, CSS 类, 统一等级中文：良好/待改善/偏弱/未评估)。"""
    if val is None:
        return "未评估", "status-missing", "未评估"
    txt = unit_fmt.format(val)
    if low <= val <= high:
        return txt, "status-normal", "良好"
    margin = max((high - low) * 0.5, 5.0 if high > 10 else 0.15)
    if val < low:
        severe = val < (low - margin)
        return f"{txt} {'↓↓' if severe else '↓'}", ("abnormal-value" if severe else "status-warning"), ("偏弱" if severe else "待改善")
    severe = val > (high + margin)
    return f"{txt} {'↑↑' if severe else '↑'}", ("abnormal-value" if severe else "status-warning"), ("偏弱" if severe else "待改善")


def _build_gait_lr_rows(
    quiet: Dict[str, Any],
    sts: Dict[str, Any],
    hr: Dict[str, Any],
    sls: Dict[str, Any],
    step: Dict[str, Any],
    refs: Dict[str, NormalReference],
    is_post_op: bool,
    affected_side: Optional[str],
    sls_cap_sec: int,
    rate_stepping_with_walk_ref: bool = False,
) -> List[Dict[str, Any]]:
    """模块 4.1：多动作左右脚（术后人群为患侧/健侧）对比表（N4 步数替代分侧步频；N5 未测满不评级；N13 借用行走参考默认不评偏弱）。"""
    groups: List[Dict[str, Any]] = []
    l_lbl = _side_label(SIDE_LEFT, is_post_op, affected_side)
    r_lbl = _side_label(SIDE_RIGHT, is_post_op, affected_side)

    if quiet.get("performed") and quiet.get("left_ratio") is not None:
        ql_v = float(quiet["left_ratio"])
        qr_v = float(quiet.get("right_ratio", round(100.0 - ql_v, 1)))
        ql, ql_css, ql_ev = _fmt_range_eval(ql_v, 45.0, 55.0)
        qr, qr_css, qr_ev = _fmt_range_eval(qr_v, 45.0, 55.0)
        groups.append({
            "param": "静立承重比例", "ref": "45.0 ~ 55.0", "unit": "%",
            "sides": [(l_lbl, ql, ql_css, ql_ev), (r_lbl, qr, qr_css, qr_ev)],
        })

    if sts.get("performed") and sts.get("left_load_ratio") is not None:
        sl_v = float(sts["left_load_ratio"])
        sr_v = float(sts.get("right_load_ratio", round(100.0 - sl_v, 1)))
        sl, sl_css, sl_ev = _fmt_range_eval(sl_v, float(refs["sts_left_ratio"].low or 45.0), float(refs["sts_left_ratio"].high or 55.0))
        sr, sr_css, sr_ev = _fmt_range_eval(sr_v, float(refs["sts_left_ratio"].low or 45.0), float(refs["sts_left_ratio"].high or 55.0))
        groups.append({
            "param": "坐站起立负重", "ref": refs["sts_left_ratio"].display_text, "unit": "%",
            "sides": [(l_lbl, sl, sl_css, sl_ev), (r_lbl, sr, sr_css, sr_ev)],
        })

    if hr.get("performed") and hr.get("forefoot_left_ratio") is not None:
        hl_v = float(hr["forefoot_left_ratio"])
        hr_v = float(hr.get("forefoot_right_ratio", round(100.0 - hl_v, 1)))
        lo = float(refs["hr_forefoot_left_ratio"].low or 45.0)
        hi = float(refs["hr_forefoot_left_ratio"].high or 55.0)
        hl, hl_css, hl_ev = _fmt_range_eval(hl_v, lo, hi)
        hr_s, hr_css, hr_ev = _fmt_range_eval(hr_v, lo, hi)
        groups.append({
            "param": "提踵前掌承重", "ref": refs["hr_forefoot_left_ratio"].display_text, "unit": "%",
            "sides": [(l_lbl, hl, hl_css, hl_ev), (r_lbl, hr_s, hr_css, hr_ev)],
        })

    if sls.get("left_performed") or sls.get("right_performed"):
        sls_sides = []
        if sls.get("left_performed"):
            lv = float(sls.get("best_left_sec") or 0.0)
            warn_l = " ⚠承重侧相反" if sls.get("left_wrong_side") else ""
            if sls.get("left_truncated_early"):
                sls_sides.append((l_lbl, f"≥{lv:.1f}（未测满）{warn_l}", "status-missing", "未测满（不评级）"))
            else:
                l_ev, l_css = _eval_normal_status(lv, refs["sls_best_left"])
                sls_sides.append((l_lbl, f"{lv:.1f}{warn_l}", l_css, l_ev))
        if sls.get("right_performed"):
            rv = float(sls.get("best_right_sec") or 0.0)
            warn_r = " ⚠承重侧相反" if sls.get("right_wrong_side") else ""
            if sls.get("right_truncated_early"):
                sls_sides.append((r_lbl, f"≥{rv:.1f}（未测满）{warn_r}", "status-missing", "未测满（不评级）"))
            else:
                r_ev, r_css = _eval_normal_status(rv, refs["sls_best_right"])
                sls_sides.append((r_lbl, f"{rv:.1f}{warn_r}", r_css, r_ev))
        if sls_sides:
            groups.append({
                "param": "单腿保持时间", "ref": format_reference_display(refs["sls_best_left"], sls_cap_sec), "unit": "s",
                "sides": sls_sides,
            })

    if step.get("performed") and int(step.get("step_count") or 0) >= 2:
        # N4：表 2.1 删除左右分侧步频，改为各侧实测步数（总步数 = 左步数 + 右步数）
        l_cnt = int(step.get("left_step_count") or 0)
        r_cnt = int(step.get("right_step_count") or 0)
        if l_cnt + r_cnt == 0:
            tot = int(step.get("step_count") or 0)
            l_cnt, r_cnt = tot // 2, tot - (tot // 2)
        step_bal_ok = abs(l_cnt - r_cnt) <= max(2, int(round(0.20 * max(l_cnt, r_cnt, 1))))
        bal_css = "status-normal" if step_bal_ok else "status-warning"
        bal_ev = "良好" if step_bal_ok else "待改善"
        groups.append({
            "param": "踏步步数", "ref": "双侧基本均衡", "unit": "步",
            "sides": [(l_lbl, f"{l_cnt}", bal_css, bal_ev), (r_lbl, f"{r_cnt}", bal_css, bal_ev)],
        })

        # N13：站立支撑相 / 单足摆动相系借用行走参考值，默认仅展示参考不评偏弱
        lst_v = step.get("left_stance_pct")
        rst_v = step.get("right_stance_pct")
        if rate_stepping_with_walk_ref:
            lst, lst_css, lst_ev = _fmt_range_eval(lst_v, 55.0, 70.0)
            rst, rst_css, rst_ev = _fmt_range_eval(rst_v, 55.0, 70.0)
        else:
            lst = f"{float(lst_v):.1f}" if lst_v is not None else "未评估"
            rst = f"{float(rst_v):.1f}" if rst_v is not None else "未评估"
            lst_css, lst_ev = ("normal-value", "参考（借用行走值）") if lst_v is not None else ("status-missing", "未评估")
            rst_css, rst_ev = ("normal-value", "参考（借用行走值）") if rst_v is not None else ("status-missing", "未评估")
        groups.append({
            "param": "站立支撑相", "ref": "55.0 ~ 70.0（借用行走，待标定）", "unit": "%",
            "sides": [(l_lbl, lst, lst_css, lst_ev), (r_lbl, rst, rst_css, rst_ev)],
        })

        lsw_v = step.get("left_swing_pct")
        rsw_v = step.get("right_swing_pct")
        if rate_stepping_with_walk_ref:
            lsw, lsw_css, lsw_ev = _fmt_range_eval(lsw_v, 30.0, 45.0)
            rsw, rsw_css, rsw_ev = _fmt_range_eval(rsw_v, 30.0, 45.0)
        else:
            lsw = f"{float(lsw_v):.1f}" if lsw_v is not None else "未评估"
            rsw = f"{float(rsw_v):.1f}" if rsw_v is not None else "未评估"
            lsw_css, lsw_ev = ("normal-value", "参考（借用行走值）") if lsw_v is not None else ("status-missing", "未评估")
            rsw_css, rsw_ev = ("normal-value", "参考（借用行走值）") if rsw_v is not None else ("status-missing", "未评估")
        groups.append({
            "param": "单足摆动相", "ref": "30.0 ~ 45.0（借用行走，待标定）", "unit": "%",
            "sides": [(l_lbl, lsw, lsw_css, lsw_ev), (r_lbl, rsw, rsw_css, rsw_ev)],
        })

        lss, lss_css, lss_ev = _fmt_range_eval(step.get("left_single_support_sec"), 0.25, 0.65, "{:.2f}")
        rss, rss_css, rss_ev = _fmt_range_eval(step.get("right_single_support_sec"), 0.25, 0.65, "{:.2f}")
        groups.append({
            "param": "单足支撑时长", "ref": "0.25 ~ 0.65（暂定参考）", "unit": "s",
            "sides": [(l_lbl, lss, lss_css, lss_ev), (r_lbl, rss, rss_css, rss_ev)],
        })

        ds_lim = float(refs["step_double_support_pct"].high or 25.0)
        ds, ds_css, ds_ev = _fmt_range_eval(step.get("double_support_pct"), 0.0, ds_lim)
        groups.append({
            "param": "双足支撑相", "ref": refs["step_double_support_pct"].display_text, "unit": "%",
            "sides": [("双足", ds, ds_css, ds_ev)],
        })

    return groups


def _build_balance_rows(
    quiet: Dict[str, Any],
    sls: Dict[str, Any],
    refs: Dict[str, NormalReference],
    fall_risk_score: Optional[float],
    evaluation_complete: bool,
    sls_cap_sec: int,
    is_post_op: bool,
    affected_side: Optional[str],
    show_experimental_fall_risk: bool = False,
) -> List[Dict[str, Any]]:
    """
    平衡与 COP 辅助参考表（C5 / C8 / N5 / N17）：
      - C8：静立 COP 与单腿 COP 均明确标为“辅助参考（不作异常判定）”
      - N5：单腿手动提前终止标“≥Xs（未测满）”且不评级
      - N17：试验性跌倒风险评分默认隐藏；开启展示时仅给数值与试验说明，不给“较低/中等/偏高”分档
    """
    rows: List[Dict[str, Any]] = []
    qp = quiet.get("cop_path_mm")
    qa = quiet.get("cop_area_mm2")
    if qp is not None:
        rows.append({
            "param": "双足静立 COP 摆动路径",
            "value": f"{float(qp):.1f}",
            "ref": "辅助参考",
            "unit": "mm",
            "eval": "辅助参考（不作异常判定）",
            "css": "normal-value",
            "is_auxiliary": True,
        })
    if qa is not None:
        rows.append({
            "param": "双足静立 COP 摆动面积",
            "value": f"{float(qa):.1f}",
            "ref": "辅助参考",
            "unit": "mm²",
            "eval": "辅助参考（不作异常判定）",
            "css": "normal-value",
            "is_auxiliary": True,
        })

    l_lbl = _side_label(SIDE_LEFT, is_post_op, affected_side)
    r_lbl = _side_label(SIDE_RIGHT, is_post_op, affected_side)
    sls_ref_txt = format_reference_display(refs["sls_best_left"], sls_cap_sec)

    for side_lbl, perf_key, st_key, sec_key, trunc_key, ws_key, path_key, area_key, ref_key in (
        (f"{l_lbl}单腿保持与稳定段 COP", "left_performed", "left_status", "best_left_sec", "left_truncated_early", "left_wrong_side", "cop_left_path_mm", "cop_left_area_mm2", "sls_best_left"),
        (f"{r_lbl}单腿保持与稳定段 COP", "right_performed", "right_status", "best_right_sec", "right_truncated_early", "right_wrong_side", "cop_right_path_mm", "cop_right_area_mm2", "sls_best_right"),
    ):
        st_code = sls.get(st_key, sls.get("status", STATUS_SKIPPED))
        if sls.get(perf_key):
            sec = float(sls.get(sec_key) or 0.0)
            cp = sls.get(path_key)
            ca = sls.get(area_key)
            cop_note = (
                f"（稳定段 COP 辅助参考：{float(cp):.0f}mm / {float(ca):.0f}mm²）"
                if cp is not None and ca is not None and sec > 0
                else ""
            )
            ws_note = " ⚠承重侧相反" if sls.get(ws_key) else ""
            if sls.get(trunc_key):
                val_txt = f"≥{sec:.1f}s（未测满）{ws_note}{cop_note}"
                ev, css = "未测满（不评级）", "status-missing"
            else:
                val_txt = f"{sec:.1f}s{ws_note}{cop_note}"
                ev, css = _eval_normal_status(sec, refs[ref_key])
        else:
            ev, css = _status_to_tier(st_code)
            val_txt = ev
        rows.append({
            "param": side_lbl,
            "value": val_txt,
            "ref": sls_ref_txt,
            "unit": "s",
            "eval": ev,
            "css": css,
            "is_auxiliary": False,
        })

    # N17：试验性跌倒风险评分默认隐藏；开启展示时仅给数值，不给等级标签
    if show_experimental_fall_risk:
        if evaluation_complete and fall_risk_score is not None:
            rows.append({
                "param": "综合跌倒风险评分（试验性）",
                "value": f"{fall_risk_score:.2f}",
                "ref": "仅作试验参考",
                "unit": "-",
                "eval": "试验性参考指标（未作等级与临床判定）",
                "css": "normal-value",
                "is_auxiliary": True,
            })
        else:
            rows.append({
                "param": "综合跌倒风险评分（试验性）",
                "value": "评估不完整，暂不计算",
                "ref": "仅作试验参考",
                "unit": "-",
                "eval": "试验性参考指标（未作等级与临床判定）",
                "css": "status-missing",
                "is_auxiliary": True,
            })

    return rows


def _build_abnormal_findings(
    table_rows: List[Dict[str, Any]],
) -> List[str]:
    """提取需重点关注的偏弱指标清单（排除未评估/不适用/无法计算/COP辅助参考）。"""
    findings: List[str] = []
    for r in table_rows:
        if r.get("is_unmeasured") or r.get("is_uncomputable"):
            continue
        if r["normal_css"] == "abnormal-value" and r["normal_status"] == "偏弱":
            disp = str(r["current_display"])
            unit_part = "" if ("未完成" in disp or "无法计算" in disp or not r["unit"] or (r["unit"] == "%" and "%" in disp)) else f" {r['unit']}"
            findings.append(
                f"{r['action_name']}·{r['param_name']}：本次 {disp}{unit_part}"
                f"（评级：偏弱，参考值 {r['normal_display']}，{r['source_note']}）。"
            )
    if not findings:
        findings.append("本次已完成实测的核心参数均处于良好或待改善范围，未见明显偏弱异常项。")
    return findings[:8]


def _build_post_op_summary(
    patient: Dict[str, Any],
    session: Dict[str, Any],
    am: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """构建术后人群患侧/健侧专项摘要（B5 / 模块 2 & 4）。"""
    pop = normalize_population_type(session.get("population_type") or patient.get("population_type"))
    if pop != POP_POST_OP:
        return None
    surgery_type = str(session.get("surgery_type") or patient.get("surgery_type") or "").strip()
    affected_side = str(session.get("affected_side") or patient.get("affected_side") or "").strip().upper()
    post_op_days = session.get("post_op_days") if session.get("post_op_days") is not None else patient.get("post_op_days")
    aff_cn = AFFECTED_SIDE_LABELS.get(affected_side, "未指定")

    highlights: List[str] = []
    quiet = am.get("quiet_stand") or {}
    sts = am.get("sit_to_stand") or {}
    hr = am.get("heel_raise") or {}

    if affected_side in (AFFECTED_LEFT, AFFECTED_RIGHT):
        def _pick_aff(left_val: Optional[float], right_val: Optional[float]) -> Optional[Tuple[float, float]]:
            if left_val is None:
                return None
            rv = right_val if right_val is not None else round(100.0 - float(left_val), 1)
            return (float(left_val), float(rv)) if affected_side == AFFECTED_LEFT else (float(rv), float(left_val))

        if quiet.get("performed") and quiet.get("left_ratio") is not None:
            pair = _pick_aff(quiet.get("left_ratio"), quiet.get("right_ratio"))
            if pair:
                highlights.append(f"静立承重：患侧 {pair[0]:.1f}% / 健侧 {pair[1]:.1f}%")
        if sts.get("performed") and sts.get("left_load_ratio") is not None:
            pair = _pick_aff(sts.get("left_load_ratio"), sts.get("right_load_ratio"))
            if pair:
                highlights.append(f"坐站起立负重：患侧 {pair[0]:.1f}% / 健侧 {pair[1]:.1f}%")
        if hr.get("performed") and hr.get("forefoot_left_ratio") is not None:
            pair = _pick_aff(hr.get("forefoot_left_ratio"), hr.get("forefoot_right_ratio"))
            if pair:
                highlights.append(f"提踵前掌承重：患侧 {pair[0]:.1f}% / 健侧 {pair[1]:.1f}%")

    return {
        "surgery_type": surgery_type or "未填写",
        "affected_side": affected_side,
        "affected_side_label": aff_cn,
        "post_op_days": post_op_days,
        "post_op_days_text": f"术后第 {int(post_op_days)} 天" if post_op_days is not None else "未填写",
        "highlights": highlights,
    }


def _build_rule_based_recommendations(
    eval_result: Dict[str, Any],
    cur_flat: Dict[str, Optional[float]],
    refs: Dict[str, NormalReference],
    has_baseline: bool,
    base_total: Optional[float],
    total_score: Optional[float],
    evaluation_complete: bool,
    pop_type: str,
    post_op_summary: Optional[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """
    E6 / E7 / F1 / F2 / N12 / N18：严格按实测结果规则触发的下肢功能训练建议（仅供参考，须由医师确认）。
      - 绝不包含肌少症、处方、蛋白质/维生素D/钙剂等营养或临床诊断措辞
      - N18：不给出具体训练处方剂量（如每日几组、每组几次、固定步频数值），仅给训练方向并提示由医师确认具体方案
      - N12：未扶动作绝不触发 R06；单腿仅在双侧差异明确时提示“重点强化较弱一侧”；单腿提前终止改为补测提示
    """
    dims = eval_result["dimensions"]
    am = eval_result["action_metrics"]
    quiet = am.get("quiet_stand") or {}
    sts = am.get("sit_to_stand") or {}
    hr = am.get("heel_raise") or {}
    sls = am.get("single_leg") or {}
    step = am.get("stepping") or {}
    baseline_assisted = bool(quiet.get("assisted", False))
    all_unassisted = bool(am.get("all_unassisted", False))

    recs: List[Dict[str, str]] = []

    # R01：坐站起立力量训练（N18：无具体组数/次数处方）
    if sts.get("performed"):
        sts_t = cur_flat.get("sts_total_time")
        sts_lim = float(refs["sts_total_time"].high or 12.0)
        reps = int(sts.get("completed_reps", 0))
        target = int(sts.get("target_reps", 5))
        if reps < target:
            recs.append({
                "rule_id": "R01_STS_REPS",
                "trigger_condition": f"坐站起立实测完成 {reps}/{target} 次（未满目标次数）",
                "category": "下肢伸膝抗阻与起坐转换训练（股四头肌）",
                "content": (
                    f"本次坐站起立实际完成 {reps}/{target} 次，提示连续起坐耐力不足。"
                    "建议在稳固扶手与旁人保护下，从较高坐面、分段式辅助起坐练习起步，循序渐进提升连续起坐能力"
                    "（具体训练剂量与方案须由医师确认）。"
                ),
            })
        elif sts_t is not None and sts_t >= sts_lim:
            recs.append({
                "rule_id": "R01_STS_TIME",
                "trigger_condition": f"5 次坐站总时间 {sts_t:.1f}s ≥ 参考值 {sts_lim:.1f}s",
                "category": "下肢伸膝抗阻与起坐转换训练（股四头肌）",
                "content": (
                    f"本次 5 次坐站耗时 {sts_t:.1f}s（高于参考值 {sts_lim:.1f}s，AWGS 2019）。"
                    "建议在安全评估后开展控制节奏的坐站起立及下肢伸膝抗阻训练，并逐步减少手部借力"
                    "（具体训练剂量与方案须由医师确认）。"
                ),
            })

    # R02：小腿踝跖屈力量与耐力训练（N9 区分单组/双组衰减文案；N18 无具体剂量）
    if hr.get("performed"):
        hr_r = cur_flat.get("hr_completion_rate")
        hr_f = cur_flat.get("hr_fatigue_drop")
        hr_lim = float(refs["hr_completion_rate"].low or 90.0)
        fat_lim = float(refs["hr_fatigue_drop"].high or 10.0)
        has_two_g = bool(hr.get("has_two_groups", False))
        triggers = []
        parts = []
        if hr_r is not None and hr_r < hr_lim:
            triggers.append(f"提踵到位率 {hr_r:.0f}% < {hr_lim:.0f}%")
            parts.append(
                f"本次提踵足跟离地到位率 {hr_r:.0f}%（参考值 ≥{hr_lim:.0f}%），建议在稳固支撑保护下开展慢抬慢落的小腿提踵及踝跖屈控制训练（仅抬脚跟、不抬脚尖）。"
            )
        if hr_f is not None and hr_f > fat_lim:
            if has_two_g:
                triggers.append(f"第 2 组较第 1 组衰减 {hr_f:.1f}% > {fat_lim:.1f}%")
                parts.append(
                    f"第 2 组较第 1 组到位率衰减 {hr_f:.1f}%（参考值 ≤{fat_lim:.1f}%），提示小腿耐力易疲劳，建议开展间歇分段式小腿耐力训练以逐步提升持续能力。"
                )
            else:
                triggers.append(f"组内前后半段衰减 {hr_f:.1f}% > {fat_lim:.1f}%")
                parts.append(
                    f"组内后半段较前半段到位率衰减 {hr_f:.1f}%（参考值 ≤{fat_lim:.1f}%），提示小腿耐力存在疲劳趋势，建议开展分段式小腿耐力训练。"
                )
        if parts:
            recs.append({
                "rule_id": "R02_HEEL_RAISE",
                "trigger_condition": "；".join(triggers),
                "category": "小腿肌群力量与踝关节控制训练",
                "content": " ".join(parts) + "（具体训练剂量与方案须由医师确认）。",
            })

    # R03：单腿静态平衡训练（N5 提前终止仅提示补测；N12 仅在双侧明显差异时提及强化较弱侧；N18 无具体剂量）
    if sls.get("performed"):
        l_perf = bool(sls.get("left_performed"))
        r_perf = bool(sls.get("right_performed"))
        l_trunc = bool(sls.get("left_truncated_early"))
        r_trunc = bool(sls.get("right_truncated_early"))
        all_trunc = ((not l_perf) or l_trunc) and ((not r_perf) or r_trunc) and (l_perf or r_perf)
        l_s = cur_flat.get("sls_best_left")
        r_s = cur_flat.get("sls_best_right")
        sls_lim = float(refs["sls_best_left"].low or 5.0)
        sls_sym = cur_flat.get("sls_symmetry_ratio")

        if all_trunc:
            recs.append({
                "rule_id": "R03_SLS_TRUNCATED",
                "trigger_condition": "单腿站立提前手动终止（未达分型计时上限）",
                "category": "单腿站立完整复测提示",
                "content": (
                    "本次单腿站立在未发生触地且未达分型计时上限前即手动终止，目前尚无法完整反映静态平衡上限，故静态平衡维度暂不评级且本次未出具综合评分。"
                    "建议后续在稳固保护下按分型计时上限重新完整测试，以获得准确的静态平衡基线"
                    "（具体复测安排由医师/治疗师确认）。"
                ),
            })
        else:
            weak_sides = []
            if l_perf and not l_trunc and l_s is not None and l_s < sls_lim:
                weak_sides.append(f"左侧 {l_s:.1f}s")
            if r_perf and not r_trunc and r_s is not None and r_s < sls_lim:
                weak_sides.append(f"右侧 {r_s:.1f}s")
            # 仅对未截断侧判定是否需要触发平衡训练建议
            need_balance_train = bool(weak_sides) or (
                not (l_trunc or r_trunc) and dims["static_balance"]["ratio"] < 0.80
            )
            if need_balance_train:
                has_asymmetry = (
                    l_perf and r_perf and not l_trunc and not r_trunc
                    and l_s is not None and r_s is not None
                    and (abs(l_s - r_s) >= 1.5 or (sls_sym is not None and sls_sym < 85.0))
                )
                asym_clause = "，并针对保持时间偏短一侧加强单足稳定训练" if has_asymmetry else ""
                detail_s = (
                    f"实测偏弱侧为 {'、'.join(weak_sides)}（低于参考值 {sls_lim:.1f}s，Vellas 1997）。"
                    if weak_sides
                    else f"实测单腿保持时间（左 {f'{l_s:.1f}' if l_s is not None else '--'}s / 右 {f'{r_s:.1f}' if r_s is not None else '--'}s）仍有提升空间。"
                )
                recs.append({
                    "rule_id": "R03_STATIC_BALANCE",
                    "trigger_condition": (
                        f"单腿实测低于参考值 {sls_lim:.1f}s"
                        if weak_sides
                        else f"单腿静态平衡维度得分率 {dims['static_balance']['ratio']*100:.0f}% < 80%"
                    ),
                    "category": "单足静态平衡递增训练",
                    "content": (
                        f"{detail_s}建议在稳固桌椅旁（有家属或治疗师站于非扶手侧保护）练习重心左右转移及短时单足支撑，"
                        f"遵循由扶到轻触再到脱手的进阶节奏{asym_clause}（具体训练剂量与方案须由医师确认）。"
                    ),
                })

    # R04：动态平衡与步态节律训练（N18：去除具体节拍 95–110 步/分 与固定时长处方）
    if step.get("performed") and (dims["dynamic_balance"]["ratio"] < 0.80 or dims["gait_rhythm"]["ratio"] < 0.80):
        cnt = int(step.get("step_count") or 0)
        ds = cur_flat.get("step_double_support_pct")
        ds_lim = float(refs["step_double_support_pct"].high or 25.0)
        if cnt < 2:
            content = (
                "本次原地踏步未能形成连续交替迈步，建议在稳固扶手支撑下先练习重心交替转移与低幅度原地抬脚，"
                "逐步建立稳定节律（具体训练剂量与方案须由医师确认）。"
            )
            trig = f"原地踏步有效步数不足（{cnt} 步）"
        else:
            ds_txt = f"双足同时着地占比 {ds:.1f}%（参考值 ≤{ds_lim:.1f}%），" if ds is not None else ""
            content = (
                f"原地踏步{ds_txt}提示动态重心转换与步态节律仍可优化。"
                "建议在安全保护下配合稳定听觉或视觉节奏进行原地交替踏步与侧向重心转移训练，逐步缩短双支撑滞留时间"
                "（具体训练剂量与方案须由医师确认）。"
            )
            trig = f"动态平衡 {dims['dynamic_balance']['ratio']*100:.0f}% / 步态节律 {dims['gait_rhythm']['ratio']*100:.0f}%"
        recs.append({
            "rule_id": "R04_DYNAMIC_GAIT",
            "trigger_condition": trig,
            "category": "动态平衡与步态节律训练",
            "content": content,
        })

    # R05：双侧承重对称性训练（严格仅由已测动作中真实检出的偏离触发；排除未测满单腿）
    asym_triggers: List[str] = []
    if quiet.get("performed") and quiet.get("left_ratio") is not None and abs(float(quiet["left_ratio"]) - 50.0) > 5.0:
        asym_triggers.append(f"静立承重 左{float(quiet['left_ratio']):.1f}%/右{100.0 - float(quiet['left_ratio']):.1f}%")
    if sts.get("performed") and sts.get("left_load_ratio") is not None and abs(float(sts["left_load_ratio"]) - 50.0) > 5.0:
        asym_triggers.append(f"坐站起立负重 左{float(sts['left_load_ratio']):.1f}%/右{100.0 - float(sts['left_load_ratio']):.1f}%")
    if hr.get("performed") and hr.get("forefoot_left_ratio") is not None and abs(float(hr["forefoot_left_ratio"]) - 50.0) > 5.0:
        asym_triggers.append(f"提踵前掌承重 左{float(hr['forefoot_left_ratio']):.1f}%/右{100.0 - float(hr['forefoot_left_ratio']):.1f}%")
    sls_sym = cur_flat.get("sls_symmetry_ratio")
    if (
        sls_sym is not None
        and not sls.get("left_truncated_early")
        and not sls.get("right_truncated_early")
        and sls_sym < float(refs["sls_symmetry_ratio"].low or 85.0)
    ):
        asym_triggers.append(f"单腿对称比 {sls_sym:.1f}%")
    step_sym = cur_flat.get("step_symmetry_error")
    if step.get("performed") and int(step.get("step_count") or 0) >= 2 and step_sym is not None and step_sym > float(refs["step_symmetry_error"].high or 10.0):
        asym_triggers.append(f"踏步支撑偏差 {step_sym:.1f}%")

    if asym_triggers:
        recs.append({
            "rule_id": "R05_BILATERAL_SYMMETRY",
            "trigger_condition": "；".join(asym_triggers),
            "category": "双侧下肢承重均衡训练",
            "content": (
                f"实测显示以下环节存在左右/患健侧不对称（{'；'.join(asym_triggers)}）。"
                "建议日常站立、起坐与踏步时结合镜面或视觉反馈，有意识向承重偏少一侧均匀分配负荷，并配合单侧闭链控制练习"
                "（具体训练剂量与方案须由医师确认）。"
            ),
        })

    # R06：逐步降低手扶支撑依赖（N1 / N12：未扶动作或轻扶基准绝不触发！）
    if (
        (not baseline_assisted)
        and (not all_unassisted)
        and dims["support_independence"].get("status") != STATUS_NOT_APPLICABLE
        and not dims["support_independence"]["missing"]
        and cur_flat.get("avg_support_ratio") is not None
        and dims["support_independence"]["ratio"] < 0.80
    ):
        recs.append({
            "rule_id": "R06_SUPPORT_REDUCTION",
            "trigger_condition": f"有扶动作平均手扶分担 {cur_flat['avg_support_ratio']:.1f}%（支撑依赖维度 {dims['support_independence']['ratio']*100:.0f}%）",
            "category": "手扶支撑阶梯脱手训练",
            "content": (
                f"本次有扶辅助动作平均手扶分担约 {cur_flat['avg_support_ratio']:.1f}%（基于未标定传感读数估算）。"
                "建议在确保安全保护的前提下，按“双手扶 → 单手扶 → 轻触 → 无扶”的阶梯逐步减少上肢代偿"
                "（具体进阶节奏与方案须由医师确认）。"
            ),
        })

    # R07：术后人群负重与保护专项提醒
    if pop_type == POP_POST_OP and post_op_summary:
        hl_txt = f"（实测：{'；'.join(post_op_summary['highlights'])}）" if post_op_summary.get("highlights") else ""
        recs.append({
            "rule_id": "R07_POST_OP_PROTECT",
            "trigger_condition": f"评估分型为术后人群（{post_op_summary['surgery_type']}，患侧：{post_op_summary['affected_side_label']}，{post_op_summary['post_op_days_text']}）",
            "category": "术后渐进负重与安全保护提示",
            "content": (
                f"受试者处于术后恢复阶段{hl_txt}，所有下肢承重及单腿动作均须严格遵循主刀医师与康复团队的负重医嘱，"
                "如出现关节肿胀、明显疼痛或不稳感，应立即中止训练并复诊。"
            ),
        })

    # R08：评估不完整补测提示（若仅因单腿手动提前终止且已触发 R03_SLS_TRUNCATED，避免重复出两条补测建议）
    if not evaluation_complete:
        reasons = am.get("incomplete_reasons") or am.get("missing_actions") or []
        only_sls_trunc = bool(reasons) and all("手动提前终止" in str(r) for r in reasons)
        already_has_sls_trunc = any(r.get("rule_id") == "R03_SLS_TRUNCATED" for r in recs)
        if not (only_sls_trunc and already_has_sls_trunc):
            reason_str = "、".join(reasons) if reasons else "部分适用动作未完成有效采集"
            recs.append({
                "rule_id": "R08_INCOMPLETE_RETEST",
                "trigger_condition": f"评估不完整（{reason_str}）",
                "category": "补测与流程复核建议",
                "content": (
                    f"本次评估存在未完成或采集无效项（{reason_str}），故未出具综合评分。"
                    "建议确认受试者状态及设备采集信号稳定后，在安全保护下补测相应动作以获取完整基线数据。"
                ),
            })

    # R09：居家环境防跌倒管理（仅完整评估且综合分 < 80 或未截断单腿/双支撑触发阈值）
    sls_m = cur_flat.get("sls_best_mean")
    sls_has_untrunc = (sls.get("left_performed") and not sls.get("left_truncated_early")) or (
        sls.get("right_performed") and not sls.get("right_truncated_early")
    )
    ds_m = cur_flat.get("step_double_support_pct")
    if (
        (evaluation_complete and total_score is not None and total_score < 80.0)
        or (sls_has_untrunc and sls_m is not None and sls_m < float(refs["sls_best_mean"].low or 5.0))
        or (ds_m is not None and ds_m > float(refs["step_double_support_pct"].high or 25.0))
    ):
        recs.append({
            "rule_id": "R09_HOME_SAFETY",
            "trigger_condition": "综合功能或平衡指标低于参考线",
            "category": "居家环境安全与防跌倒管理",
            "content": (
                "保持室内光线充足，清除地面障碍物，做好地面防滑；浴室及床边安装稳固扶手，"
                "夜间起身遵循“慢坐—停顿—稳站”三步原则。"
            ),
        })

    # R10：复评随访追踪（无具体训练剂量与营养/肌少症措辞）
    if evaluation_complete and has_baseline and base_total is not None and total_score is not None and total_score >= base_total + 2.0:
        recs.append({
            "rule_id": "R10_FOLLOWUP_IMPROVED",
            "trigger_condition": f"综合评分较对比基准提升 +{total_score - base_total:.1f} 分",
            "category": "阶段性正向反馈与复评追踪",
            "content": (
                f"本次综合评分较对比基准提升 +{total_score - base_total:.1f} 分，提示近期功能训练取得积极进展。"
                "建议在医师确认后维持规律训练节奏，并按随访计划在同一传感垫标准流程下定期复评追踪。"
            ),
        })
    else:
        recs.append({
            "rule_id": "R10_FOLLOWUP_PLAN",
            "trigger_condition": "标准周期随访规则",
            "category": "周期性复评追踪建议",
            "content": (
                "建议在医师指导下开展规律下肢功能训练，按临床随访周期在相同分型与测试条件下定期复评，"
                "系统将自动对照参考值与个人历史基线，客观记录功能演变趋势。"
            ),
        })

    return recs


def _build_metric_definitions(sls_cap_sec: int, pop_label_cn: str) -> List[Dict[str, str]]:
    """
    用户复核补充要求：清晰说明各动作检测循环（起点 → 顶点/稳态 → 终点）与核心指标算法定义，
    使临床医生与复核人员一眼核验每个数字的计算口径。
    """
    return [
        {
            "action": "基准标定：静立称重",
            "cycle": "空垫调零去漂移 → 自动剔除边缘坏点/误踩 → 截取最长 4s 最平稳连续站立窗口（总负荷 CV 与左右比波动最小）",
            "formula": "基准总负荷 = 稳态窗足底总读数中位数；左右足边界 = 双足横断面物理谷底列；静立左右占比 = 单足负荷 ÷ 总负荷 × 100%。",
        },
        {
            "action": "动作 1：坐站起立（5×STS）",
            "cycle": "1 次循环：静坐稳态（足底负荷 ≤ 回坐阈值）→ 发力起立（跨越起立阈值，即为单次起点）→ 双足站直达峰 → 回坐至回坐阈值（单次终点）；若起始为站姿自动跳过直至首次坐稳。",
            "formula": "5 次总耗时 = 第 1 次起立起点至第 5 次完全站直峰值时刻（满 5 次自动结束计时）；起立左右负重 = 各次站直平台段左右足负荷占比均值。",
        },
        {
            "action": "动作 2：双足提踵",
            "cycle": "1 次循环：双足全掌平站（足跟受压）→ 提踵起动（足跟压力占比降至平站占比的 58% 以下，重心移至前掌/脚尖）→ 提踵到位（足跟占比 ≤ 8% 或 ≤ 平站×18%，且双前掌同时承重）→ 足跟回落平站（占比恢复 ≥ 75%）。",
            "formula": "到位率 = 前 10 次中足跟完全离地到位次数 ÷ 10 × 100%（超额次数仅记录不计入分母）；节律 CV = 有效提踵峰值间隔标准差 ÷ 均值 × 100%；前掌承重比取到位顶峰前掌区域左右占比。",
        },
        {
            "action": "动作 3：单腿站立",
            "cycle": "有效保持段：起点 = 抬起脚负荷降至抬脚阈值（< 8% 静立基准）且支撑脚单足主压力簇承重 > 25% 持续 ≥ 0.10s；终点 = 抬起脚负荷回升至触地阈值（≥ 15% 静立基准，记触地 1 次）或达到分型上限（当前 {cap}s），未触地且提前停止标“手动终止/未测满”。".format(cap=sls_cap_sec),
            "formula": "单腿保持时间 = 连续最长未触地持续时长（s）；对称比 = 较短侧 ÷ 较长侧 × 100%；稳态 COP 剔除抬脚后 0.5s 及落地前 0.2s 计算摆动路径（mm）与 95% 椭圆面积（mm²）。",
        },
        {
            "action": "动作 4：原地踏步",
            "cycle": "单步检测循环（左/右足独立滞回识别）：全足触地支撑 → 负荷降至该侧 90 分位峰值的 14% 以下判定离地（摆动相起点）→ 负荷回升至 22% 以上判定再次着地（计 1 步，进入下一支撑相）。",
            "formula": "总步数 = 左脚着地步数 + 右脚着地步数；有效踏步时长 = 首次步态状态切换至末次切换总时长；统一踏步步频 = 总步数 ÷ 有效踏步时长 × 60（步/分）；站立相/摆动相/双支撑相均在有效踏步段逐帧统计。",
        },
        {
            "action": "支撑依赖与 100 分折算",
            "cycle": "支撑依赖仅对“单手扶 / 双手扶”动作评估，未扶动作与轻扶标定均标“不适用”并从分母扣除；综合评分针对当前分型（{pop}）的适用维度汇总。".format(pop=pop_label_cn),
            "formula": "手扶分担比例 = (静立基准 − 动作足底承重) ÷ 静立基准 × 100%（未标定估算）；综合评分 = 适用维度实得分之和 ÷ 适用维度满分之和 × 100（仅“尝试未完成”计 0 分；必做动作跳过/无效不出总分；复评若分型变更不直接对比总分）。",
        },
    ]


def build_dual_standard_report_data(
    patient: Dict[str, Any],
    current_session: Dict[str, Any],
    eval_result: Dict[str, Any],
    compared_session: Optional[Dict[str, Any]] = None,
    compared_label: Optional[str] = None,
    history_sessions: Optional[List[Dict[str, Any]]] = None,
    trials: Optional[List[Dict[str, Any]]] = None,
    visuals: Optional[Dict[str, Any]] = None,
    runtime_refs: Optional[Dict[str, NormalReference]] = None,
    runtime_options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    生成 V2.0 十模块合规报告所需的完整数据模型（全面集成第二轮复核意见 N1–N18、C1 折算与指标算法定义）：
      - 首次评估（compared_session is None）：仅对照参考值
      - 复评（compared_session is not None）：对照参考值 + 所选个人对比基准（若分型变更则不直接对比综合总分）
    """
    refs = runtime_refs if runtime_refs is not None else get_runtime_references()
    opts = dict(get_runtime_options())
    if runtime_options:
        opts.update(runtime_options)
    show_experimental_fall_risk = bool(opts.get("show_experimental_fall_risk", False))
    rate_stepping_with_walk_ref = bool(opts.get("rate_stepping_with_walk_ref", False))

    has_baseline = compared_session is not None
    cur_flat = _extract_flat_metrics(eval_result)
    base_flat = _extract_flat_from_session_record(compared_session) if has_baseline else {}

    if has_baseline:
        base_date = str(compared_session.get("created_time", ""))[:10]
        base_visit = compared_session.get("visit_number", 1)
        resolved_label = compared_label or (
            f"首次测试 T0（{base_date}）" if base_visit == 1 else f"第{base_visit}次评估（{base_date}）"
        )
    else:
        resolved_label = "首次建档（仅对照参考值）"

    pop_type = normalize_population_type(current_session.get("population_type") or patient.get("population_type"))
    pop_label_cn = get_population_label(pop_type)
    base_pop_raw = compared_session.get("population_type") if has_baseline else None
    base_pop_type = normalize_population_type(base_pop_raw) if base_pop_raw else pop_type
    population_changed = bool(has_baseline and base_pop_raw and base_pop_type != pop_type)
    base_pop_label_cn = get_population_label(base_pop_type)

    is_post_op = (pop_type == POP_POST_OP)
    affected_side = str(current_session.get("affected_side") or patient.get("affected_side") or "").strip().upper()
    l_lbl = _side_label(SIDE_LEFT, is_post_op, affected_side)
    r_lbl = _side_label(SIDE_RIGHT, is_post_op, affected_side)

    am = eval_result["action_metrics"]
    quiet = am.get("quiet_stand") or {}
    sts = am.get("sit_to_stand") or {}
    hr = am.get("heel_raise") or {}
    sls = am.get("single_leg") or {}
    step = am.get("stepping") or {}
    dims = eval_result["dimensions"]
    baseline_assisted = bool(quiet.get("assisted", current_session.get("baseline_assisted", False)))
    all_unassisted = bool(am.get("all_unassisted", False))
    sls_cap_sec = int(am.get("sls_cap_sec") or 15)
    evaluation_complete = bool(eval_result.get("evaluation_complete", eval_result.get("total_score") is not None))
    is_normalized_score = bool(eval_result.get("is_normalized_score", False))
    raw_applicable_score = float(eval_result.get("raw_applicable_score", 0.0))
    applicable_max_score = float(eval_result.get("applicable_max_score", 100.0))
    normalization_note = str(eval_result.get("normalization_note") or "")

    # 1. 核心参数对照表行（严格对应 4 大动作 + 支撑依赖，全面覆盖 N1/N4/N5/N8/N9/N13）
    if hr.get("performed"):
        if hr.get("has_two_groups"):
            hr_fat_side = f"第1组 {hr.get('group1_rate_pct', 0):.0f}% → 第2组 {hr.get('group2_rate_pct', 0):.0f}%"
        else:
            hr_fat_side = "仅采集 1 组（组内前后半段对比）"
    else:
        hr_fat_side = ACTION_STATUS_LABELS.get(hr.get("status", STATUS_SKIPPED), "未评估")

    hr_target = int(hr.get("target_reps", 10))
    hr_total_att = int(hr.get("total_attempted_reps") or hr.get("attempted_reps") or 0)
    if hr.get("performed"):
        if hr_total_att > hr_target:
            hr_side_info = f"到位 {hr.get('achieved_reps', 0)}/{hr_target} 次（实做{hr_total_att}次，按前{hr_target}次计）"
        else:
            hr_side_info = f"到位 {hr.get('achieved_reps', 0)}/{hr_target} 次"
    else:
        hr_side_info = ACTION_STATUS_LABELS.get(hr.get("status", STATUS_SKIPPED), "未评估")

    sts_status = sts.get("status", STATUS_SKIPPED)
    hr_status = hr.get("status", STATUS_SKIPPED)
    sls_status = sls.get("status", STATUS_SKIPPED)
    sls_l_status = sls.get("left_status", sls_status)
    sls_r_status = sls.get("right_status", sls_status)
    step_status = step.get("status", STATUS_SKIPPED)

    support_ref_text = (
        f"单手≤{refs['support_ratio_one_hand'].high:.0f}% / "
        f"双手≤{refs['support_ratio_two_hands'].high:.0f}%（未扶不计）"
    )
    if baseline_assisted:
        sup_row_status = STATUS_NOT_APPLICABLE
        sup_side_info = "静立轻扶基准"
    elif all_unassisted or dims["support_independence"].get("status") == STATUS_NOT_APPLICABLE:
        sup_row_status = STATUS_NOT_APPLICABLE
        sup_side_info = "未扶动作不计算"
    elif cur_flat.get("avg_support_ratio") is not None:
        sup_row_status = STATUS_COMPLETED
        sup_side_info = "仅统计有扶动作"
    else:
        sup_row_status = STATUS_SKIPPED
        sup_side_info = "未评估"

    step_eff_dur = float(step.get("effective_duration_sec") or step.get("duration_sec") or 0.0)
    step_cad_side = (
        f"{step.get('step_count', 0)} 步 / {step_eff_dur:.1f}s"
        if step.get("performed")
        else ACTION_STATUS_LABELS.get(step_status, "未评估")
    )

    row_specs = [
        ("坐站起立", "sts_total_time", sts_status, f"完成 {sts.get('completed_reps', 0)}/{sts.get('target_reps', 5)} 次" if sts.get("performed") else ACTION_STATUS_LABELS.get(sts_status, "未评估")),
        ("坐站起立", "sts_left_ratio", sts_status, f"{l_lbl} / {r_lbl}" if sts.get("performed") else ACTION_STATUS_LABELS.get(sts_status, "未评估")),
        ("提踵", "hr_completion_rate", hr_status, hr_side_info),
        ("提踵", "hr_rhythm_cv", hr_status, "前 10 次节律" if hr.get("performed") else ACTION_STATUS_LABELS.get(hr_status, "未评估")),
        ("提踵", "hr_forefoot_left_ratio", hr_status, f"{l_lbl} / {r_lbl}前掌" if hr.get("performed") else ACTION_STATUS_LABELS.get(hr_status, "未评估")),
        ("提踵", "hr_fatigue_drop", hr_status, hr_fat_side),
        ("单腿站立", "sls_best_left", sls_l_status, f"{l_lbl}支撑" if sls.get("left_performed") else ACTION_STATUS_LABELS.get(sls_l_status, "未评估")),
        ("单腿站立", "sls_best_right", sls_r_status, f"{r_lbl}支撑" if sls.get("right_performed") else ACTION_STATUS_LABELS.get(sls_r_status, "未评估")),
        ("单腿站立", "sls_symmetry_ratio", sls_status, f"{l_lbl}/{r_lbl}对称" if (sls.get("left_performed") and sls.get("right_performed")) else ("不适用" if sls_status == STATUS_NOT_APPLICABLE else "单侧/未评估")),
        ("原地踏步", "step_cadence", step_status, step_cad_side),
        ("原地踏步", "step_double_support_pct", step_status, "动态平衡" if step.get("performed") else ACTION_STATUS_LABELS.get(step_status, "未评估")),
        ("原地踏步", "step_symmetry_error", step_status, f"{l_lbl} vs {r_lbl}支撑" if step.get("performed") else ACTION_STATUS_LABELS.get(step_status, "未评估")),
        ("原地踏步", "step_rhythm_cv", step_status, "步间节律" if step.get("performed") else ACTION_STATUS_LABELS.get(step_status, "未评估")),
        ("支撑依赖", "avg_support_ratio", sup_row_status, sup_side_info),
    ]

    table_rows: List[Dict[str, Any]] = []
    for action_name, key, act_st, side_info in row_specs:
        ref = refs[key]
        cur_val = cur_flat.get(key)
        norm_disp = format_reference_display(ref, sls_cap_sec=sls_cap_sec)
        param_name = ref.label
        src_note = ref.source_note
        is_unmeasured = False
        is_uncomputable = False

        # N1 / C3：支撑依赖度特殊处理（未扶动作 -> 不适用，已扶 -> 标注未标定）
        if key == "avg_support_ratio":
            param_name = "支撑依赖度（手扶分担体重比例）"
            if baseline_assisted:
                norm_disp = "轻扶基准不计算"
                cur_display = "轻扶基准（不计算）"
                norm_status, norm_css = "不适用", "status-missing"
                is_unmeasured = True
            elif all_unassisted or sup_row_status == STATUS_NOT_APPLICABLE:
                norm_disp = "未扶不计算"
                cur_display = "不适用（未扶）"
                norm_status, norm_css = "不适用", "status-missing"
                is_unmeasured = True
            elif cur_val is None:
                norm_disp = support_ref_text
                cur_display = "未评估"
                norm_status, norm_css = "未评估", "status-missing"
                is_unmeasured = True
            else:
                norm_disp = support_ref_text
                cur_display = f"{cur_val:.1f}（未标定）"
                src_note = "基于未标定传感读数估算（待临床标定）"
                sup_dim = dims["support_independence"]
                norm_status = sup_dim.get("tier_label") or score_label_cn(sup_dim.get("tier", "good"))
                norm_css = sup_dim.get("css_class", "status-normal")

        # N5：单腿手动提前终止 -> 标“≥Xs（未测满）”，不评级
        elif key == "sls_best_left" and sls.get("left_performed") and sls.get("left_truncated_early") and cur_val is not None:
            warn_l = " ⚠承重侧相反" if sls.get("left_wrong_side") else ""
            cur_display = f"≥{cur_val:.1f}（未测满）{warn_l}"
            norm_status, norm_css = "未测满（不评级）", "status-missing"
            is_unmeasured = True

        elif key == "sls_best_right" and sls.get("right_performed") and sls.get("right_truncated_early") and cur_val is not None:
            warn_r = " ⚠承重侧相反" if sls.get("right_wrong_side") else ""
            cur_display = f"≥{cur_val:.1f}（未测满）{warn_r}"
            norm_status, norm_css = "未测满（不评级）", "status-missing"
            is_unmeasured = True

        # C7 & N5：单腿左右对称比
        elif key == "sls_symmetry_ratio" and sls.get("left_performed") and sls.get("right_performed"):
            if cur_val is None:
                cur_display = "无法计算"
                norm_status, norm_css = "无法计算", "status-missing"
                is_uncomputable = True
            elif sls.get("left_truncated_early") or sls.get("right_truncated_early"):
                cur_display = f"{cur_val:.1f}（含未测满侧）"
                norm_status, norm_css = "未测满（供参考）", "status-missing"
                is_unmeasured = True
            else:
                cur_display = f"{cur_val:.1f}"
                norm_status, norm_css = _eval_normal_status(cur_val, ref, action_status=act_st)

        # B6 & N9：提踵衰减（仅采 1 组时参数名动态改为“组内前半与后半到位率变化”）
        elif key == "hr_fatigue_drop" and hr.get("performed"):
            if not hr.get("has_two_groups"):
                param_name = "组内前半与后半到位率变化"
            if cur_val is None:
                cur_display = "无法计算"
                norm_status, norm_css = "无法计算", "status-missing"
                is_uncomputable = True
            else:
                g_chg = hr.get("group2_change_pct")
                cur_display = f"{float(g_chg):+.1f}" if (hr.get("has_two_groups") and g_chg is not None) else f"{float(cur_val):.1f}（衰减）"
                norm_status, norm_css = _eval_normal_status(cur_val, ref, action_status=act_st)

        # N13：原地踏步步频借用行走参考值，默认仅展示参考，不标红偏弱
        elif key == "step_cadence" and step.get("performed") and cur_val is not None:
            cur_display = f"{cur_val:.1f}"
            if rate_stepping_with_walk_ref:
                norm_status, norm_css = _eval_normal_status(cur_val, ref, action_status=act_st)
            else:
                norm_status, norm_css = "参考（借用行走值）", "normal-value"

        else:
            norm_status, norm_css = _eval_normal_status(cur_val, ref, action_status=act_st)
            if key == "sts_total_time" and sts.get("performed") and int(sts.get("completed_reps", 0)) < int(sts.get("target_reps", 5)):
                norm_status = "偏弱" if int(sts.get("completed_reps", 0)) <= 2 else "待改善"
                norm_css = "abnormal-value" if norm_status == "偏弱" else "status-warning"

            if cur_val is None:
                cur_display, _ = _status_to_tier(act_st)
                if act_st in SCORABLE_STATUSES:
                    if key == "sts_total_time":
                        cur_display = f"0/{sts.get('target_reps', 5)} 次（未完成）"
                        norm_status, norm_css = "偏弱", "abnormal-value"
                    else:
                        cur_display = "无法计算"
                        norm_status, norm_css = "无法计算", "status-missing"
                        is_uncomputable = True
                else:
                    is_unmeasured = True
            elif key in ("sts_left_ratio", "hr_forefoot_left_ratio"):
                cur_display = f"{cur_val:.1f}% / {100.0 - cur_val:.1f}%"
            else:
                cur_display = f"{cur_val:.1f}"
                if key == "sls_best_left" and sls.get("left_wrong_side"):
                    cur_display += " ⚠承重侧相反"
                elif key == "sls_best_right" and sls.get("right_wrong_side"):
                    cur_display += " ⚠承重侧相反"

        # 术后人群动态替换左侧参数名称为患/健侧更直观
        if is_post_op and key == "sls_best_left":
            param_name = f"{l_lbl}单腿较佳保持时间"
        elif is_post_op and key == "sls_best_right":
            param_name = f"{r_lbl}单腿较佳保持时间"
        elif key == "sts_left_ratio":
            param_name = f"起立{l_lbl}/{r_lbl}负重比例"
        elif key == "hr_forefoot_left_ratio":
            param_name = f"提踵{l_lbl}/{r_lbl}前掌负重"

        # 个人历史对比
        if has_baseline:
            base_val = base_flat.get(key)
            if base_val is None:
                base_display = "未评估"
            elif key in ("sts_left_ratio", "hr_forefoot_left_ratio"):
                base_display = f"{base_val:.1f}% / {100.0 - base_val:.1f}%"
            else:
                base_display = f"{base_val:.1f}"

            if is_uncomputable:
                change = {"text": "无法对比", "arrow": "", "css_class": "status-missing", "status": "missing"}
            elif is_unmeasured and act_st == STATUS_NOT_APPLICABLE:
                change = {"text": "不适用", "arrow": "", "css_class": "status-missing", "status": "not_applicable"}
            elif is_unmeasured and (
                (key == "sls_best_left" and sls.get("left_truncated_early"))
                or (key == "sls_best_right" and sls.get("right_truncated_early"))
                or (key == "sls_symmetry_ratio" and (sls.get("left_truncated_early") or sls.get("right_truncated_early")))
            ):
                change = {"text": "本次未测满，暂不对比", "arrow": "", "css_class": "status-missing", "status": "missing"}
            else:
                change = _eval_baseline_change(cur_val, base_val, ref, action_status=act_st)
                if key == "sts_total_time" and sts.get("performed"):
                    base_sts = (compared_session.get("action_metrics") or {}).get("sit_to_stand") or {}
                    if base_sts.get("performed"):
                        cur_reps = int(sts.get("completed_reps", 0))
                        base_reps = int(base_sts.get("completed_reps", 0))
                        if cur_reps < base_reps:
                            change = {"text": f"完成次数减少({cur_reps} vs {base_reps}次) ↓", "arrow": "↓", "css_class": "abnormal-value", "status": "declined"}
                        elif cur_reps > base_reps:
                            change = {"text": f"完成次数增加({cur_reps} vs {base_reps}次) ↑", "arrow": "↑", "css_class": "status-normal", "status": "improved"}
        else:
            base_display = "首次建档"
            change = {"text": "基线留档", "arrow": "", "css_class": "normal-value", "status": "baseline"}

        table_rows.append({
            "action_name": action_name,
            "key": key,
            "param_name": param_name,
            "side_info": side_info,
            "current_display": cur_display,
            "current_css": norm_css,
            "normal_display": norm_disp,
            "normal_status": norm_status,
            "normal_css": norm_css,
            "source_note": src_note,
            "is_provisional": bool(ref.is_provisional),
            "baseline_display": base_display,
            "change_text": change["text"],
            "change_arrow": change["arrow"],
            "change_css": change["css_class"],
            "unit": ref.unit,
            "is_unmeasured": is_unmeasured,
            "is_uncomputable": is_uncomputable,
        })

    # 2. 综合总分（C1 折算明确标注“按适用项折算，适用满分 X 分”；复评分型变更时不直接比总分）
    total_score = eval_result.get("total_score")
    total_ref = refs["total_score"]
    if evaluation_complete and total_score is not None:
        total_norm_status, total_norm_css = _eval_normal_status(total_score, total_ref)
        if is_normalized_score:
            total_score_display = f"{total_score:.1f} / 100 分（按适用项折算，适用满分 {applicable_max_score:.1f} 分）"
        else:
            total_score_display = f"{total_score:.1f} / 100 分"

        if has_baseline and population_changed:
            base_total = None
            score_delta = None
            total_change_text = f"分型变更（{base_pop_label_cn} → {pop_label_cn}），综合分不直接对比"
            total_change_css = "status-warning"
        elif has_baseline and compared_session.get("total_score") is not None:
            base_total = float(compared_session["total_score"])
            score_delta = round(total_score - base_total, 1)
            if score_delta >= 5.0:
                total_change_text = f"+{score_delta:.1f} 分（明显改善 ↑）"
                total_change_css = "status-normal"
            elif score_delta >= 2.0:
                total_change_text = f"+{score_delta:.1f} 分（稳步改善 ↗）"
                total_change_css = "status-normal"
            elif score_delta > -2.0:
                total_change_text = f"{score_delta:+.1f} 分（基本持平 →）"
                total_change_css = "normal-value"
            else:
                total_change_text = f"{score_delta:.1f} 分（略有回落 ↓）"
                total_change_css = "abnormal-value"
        elif has_baseline:
            base_total = None
            score_delta = None
            total_change_text = "对比基准评估不完整，暂不计算总分差值"
            total_change_css = "status-missing"
        else:
            base_total = None
            score_delta = None
            total_change_text = "首次建档（已作为后续复评对照基准）"
            total_change_css = "normal-value"
    else:
        total_score = None
        base_total = None if population_changed else (
            float(compared_session["total_score"]) if (has_baseline and compared_session.get("total_score") is not None) else None
        )
        score_delta = None
        total_norm_status = "评估不完整"
        total_norm_css = "status-missing"
        total_score_display = "评估不完整，未出具综合评分"
        total_change_text = (
            f"分型变更（{base_pop_label_cn} → {pop_label_cn}）且本次评估不完整，暂不对比总分"
            if population_changed
            else "本次评估不完整，暂不进行综合总分对比"
        )
        total_change_css = "status-missing"

    # 为人形图各部位补充较对比基准的 Δ 箭头（基于 ratio 百分比变化，兼容历史旧库）
    base_parts = (compared_session.get("body_part_scores") or {}) if has_baseline else {}
    enriched_parts: Dict[str, Dict[str, Any]] = {}
    for pkey, pdata in eval_result["body_parts"].items():
        item = dict(pdata)
        if has_baseline and pkey in base_parts:
            bp = base_parts[pkey]
            bp_miss = bool(bp.get("missing"))
            cur_miss = bool(item.get("missing"))
            if item.get("status") == STATUS_NOT_APPLICABLE or item.get("unrated"):
                item["trend_arrow"] = ""
                item["trend_text"] = ""
            elif not cur_miss and bp_miss:
                item["trend_arrow"] = "↑"
                item["trend_text"] = "新增完成↑"
            elif cur_miss and not bp_miss:
                item["trend_arrow"] = ""
                item["trend_text"] = ""
            elif not cur_miss:
                cur_r = float(item.get("ratio", 0.0))
                if bp.get("ratio") is not None:
                    old_r = float(bp["ratio"])
                elif bp.get("max_score"):
                    old_r = float(bp.get("score", 0.0)) / max(float(bp["max_score"]), 1e-6)
                else:
                    old_r = cur_r
                diff_pct = round((cur_r - old_r) * 100.0, 0)
                if diff_pct >= 5.0:
                    item["trend_arrow"] = "↑"
                    item["trend_text"] = f"+{diff_pct:.0f}%↑"
                elif diff_pct <= -5.0:
                    item["trend_arrow"] = "↓"
                    item["trend_text"] = f"{diff_pct:.0f}%↓"
                else:
                    item["trend_arrow"] = "→"
                    item["trend_text"] = "持平"
            else:
                item["trend_arrow"] = ""
                item["trend_text"] = ""
        else:
            item["trend_arrow"] = ""
            item["trend_text"] = ""
        enriched_parts[pkey] = item

    # 3. 综合评估结论（统一口径、无诊断语、C1 折算说明与分型变更说明）
    base_dims = (compared_session.get("dimension_scores") or {}) if has_baseline else {}
    conclusions: List[str] = []
    if evaluation_complete and total_score is not None:
        norm_note = (
            f"（按适用项折算，适用满分 {applicable_max_score:.1f} 分，原始得分 {raw_applicable_score:.1f} ÷ {applicable_max_score:.1f} × 100）"
            if is_normalized_score
            else ""
        )
        if has_baseline and population_changed:
            conclusions.append(
                f"总体功能评估：本次综合评分 {total_score:.1f} / 100 分{norm_note}（综合评级：{total_norm_status}，参考值 ≥{total_ref.low:.0f} 分）。"
                f"由于本次分型由【{base_pop_label_cn}】变更为【{pop_label_cn}】，综合总分不直接对比，请重点关注以下各维度得分率与单项实测指标变化。"
            )
        elif has_baseline and base_total is not None:
            conclusions.append(
                f"总体功能评估：本次综合评分 {total_score:.1f} / 100 分{norm_note}（综合评级：{total_norm_status}，参考值 ≥{total_ref.low:.0f} 分）；"
                f"较对比基准【{resolved_label}】的 {base_total:.1f} 分变化 {total_change_text}。"
            )
        else:
            conclusions.append(
                f"总体功能评估：本次为首次建档测试，综合评分 {total_score:.1f} / 100 分{norm_note}（综合评级：{total_norm_status}，参考值 ≥{total_ref.low:.0f} 分），"
                "本次数据已存档，后续复评将同时对照参考值与个人历史基准量化变化。"
            )
    else:
        reasons_txt = "、".join(am.get("incomplete_reasons") or am.get("missing_actions") or ["部分必做动作未完成有效采集"])
        conclusions.append(
            f"评估完整性说明：本次评估存在未完成或采集无效项（{reasons_txt}），"
            "依据 V2.0 协议规则，本次【评估不完整，未出具综合评分】，下表仅如实展示已完成动作的客观实测结果。"
        )

    for dkey, d in dims.items():
        if d.get("missing"):
            if d.get("status") == STATUS_NOT_APPLICABLE:
                reason = str(d.get("na_reason") or "").strip()
                reason_txt = f"（{reason}，已从评分分母扣除）" if reason else "（本分型/条件下不适用，已从评分分母扣除）"
                conclusions.append(f"{d['label']}：不适用{reason_txt}。")
            elif d.get("status") == "truncated_early":
                conclusions.append(f"{d['label']}：未测满（手动提前终止，暂不参与评级与计分，建议按分型上限重新完整测试）。")
            continue
        delta_note = ""
        if has_baseline and dkey in base_dims and not base_dims[dkey].get("missing"):
            old_r = float(base_dims[dkey].get("ratio", 0.0)) * 100.0
            cur_r = float(d.get("ratio", 0.0)) * 100.0
            diff_r = round(cur_r - old_r, 1)
            if diff_r >= 5.0:
                delta_note = f"，较{resolved_label}得分率提升 +{diff_r:.1f}% ↑"
            elif diff_r <= -5.0:
                delta_note = f"，较{resolved_label}得分率回落 {diff_r:.1f}% ↓"
            else:
                delta_note = f"，较{resolved_label}基本持平"
        part_note = "（部分子动作未测，按已测子项满分折算）" if d.get("partial_missing") else ""
        conclusions.append(
            f"{d['label']}：得分 {d['score']:.1f} / {d['max_score']:.1f} 分（得分率 {d['ratio']*100:.0f}%，维度评级：{score_label_cn(d['tier'])}）"
            + part_note + delta_note + "。"
        )

    # 4. C5 / N17 试验性跌倒风险评分（仅在评估完整时计算数值；默认不在报告中显示，显示时亦不分级）
    fall_risk_score: Optional[float] = None
    if evaluation_complete and total_score is not None:
        fall_risk = max(0.0, min(1.0, (100.0 - total_score) / 100.0 * 0.65))
        sls_mean = cur_flat.get("sls_best_mean")
        sls_lim = float(refs["sls_best_mean"].low or 5.0)
        if sls.get("status") != STATUS_NOT_APPLICABLE:
            if sls_mean is None or sls_mean < sls_lim:
                fall_risk += 0.20
            elif sls_mean < sls_lim * 2.0:
                fall_risk += 0.08
        sts_t_val = cur_flat.get("sts_total_time")
        if sts_t_val is not None and sts_t_val >= float(refs["sts_total_time"].high or 12.0):
            fall_risk += 0.10
        ds_val = cur_flat.get("step_double_support_pct")
        if ds_val is not None and ds_val > float(refs["step_double_support_pct"].high or 25.0):
            fall_risk += 0.05
        fall_risk_score = round(min(0.98, max(0.05, fall_risk)), 2)

    # 5. 各模块表格、术后摘要与指标算法定义
    trial_list = list(trials or [])
    post_op_summary = _build_post_op_summary(patient, current_session, am)
    action_overview_rows = _build_action_overview_rows(trial_list, am, dims, refs, sls_cap_sec)
    trial_summary_rows = _build_trial_summary_rows(trial_list, am, dims, refs, sls_cap_sec, baseline_assisted)
    gait_lr_rows = _build_gait_lr_rows(
        quiet, sts, hr, sls, step, refs, is_post_op, affected_side, sls_cap_sec,
        rate_stepping_with_walk_ref=rate_stepping_with_walk_ref,
    )
    balance_rows = _build_balance_rows(
        quiet, sls, refs, fall_risk_score, evaluation_complete, sls_cap_sec, is_post_op, affected_side,
        show_experimental_fall_risk=show_experimental_fall_risk,
    )
    abnormal_findings = _build_abnormal_findings(table_rows)
    recommendations = _build_rule_based_recommendations(
        eval_result=eval_result,
        cur_flat=cur_flat,
        refs=refs,
        has_baseline=has_baseline,
        base_total=base_total,
        total_score=total_score,
        evaluation_complete=evaluation_complete,
        pop_type=pop_type,
        post_op_summary=post_op_summary,
    )
    metric_definitions = _build_metric_definitions(sls_cap_sec, pop_label_cn)

    vis = dict(visuals or {})
    analyzed_frames = int(quiet.get("frame_count") or 0) + sum(
        int(tm.get("frame_count") or 0)
        for key in ("sit_to_stand", "heel_raise", "single_leg", "stepping")
        for tm in ((am.get(key) or {}).get("trials") or [])
    )
    total_frames = int(
        vis.get("total_frames")
        or sum(int(t.get("frame_count") or 0) for t in trial_list if t.get("status") in SCORABLE_STATUSES)
        or analyzed_frames
    )
    completed_action_count = int(am.get("completed_action_count", 0))
    applicable_action_count = int(am.get("applicable_action_count", 4))
    under_planned_actions = list(am.get("under_planned_actions") or [])
    if evaluation_complete:
        if under_planned_actions:
            completion_status_summary = (
                f"{completed_action_count}/{applicable_action_count} 项已完成"
                f"（其中 {len(under_planned_actions)} 项未采满计划遍数）"
            )
            completion_status_css = "exec-done"
        else:
            completion_status_summary = f"{completed_action_count}/{applicable_action_count} 项已按计划遍数完成有效采集"
            completion_status_css = "exec-done"
    else:
        inc_reasons = am.get("incomplete_reasons") or []
        if inc_reasons and all("手动提前终止" in str(r) for r in inc_reasons):
            completion_status_summary = "单腿站立手动提前终止（未测满），暂未出具综合评分"
        else:
            completion_status_summary = "存在未评估、未测满或采集无效项，未出具综合评分"
        completion_status_css = "status-warning"

    completed_trial_count = sum(1 for t in trial_list if t.get("status") in SCORABLE_STATUSES) if trial_list else (
        completed_action_count + (1 if quiet.get("performed") else 0)
    )
    total_trial_count = sum(1 for t in trial_list if t.get("status") != STATUS_NOT_APPLICABLE) if trial_list else (applicable_action_count + 1)
    actual_sample_rate_hz = _compute_actual_sample_rate(trial_list, am)

    quiet_calibration_status = "标定完成" if quiet.get("performed") else "标定异常"
    quiet_calibration_css = "exec-done" if quiet.get("performed") else "abnormal-value"

    return {
        "patient": patient,
        "session": current_session,
        "compared_session": compared_session,
        "has_baseline": has_baseline,
        "compared_label": resolved_label,
        "population_type": pop_type,
        "population_label": pop_label_cn,
        "population_changed": population_changed,
        "base_population_label": base_pop_label_cn,
        "is_post_op": is_post_op,
        "post_op_summary": post_op_summary,
        "evaluation_complete": evaluation_complete,
        "is_normalized_score": is_normalized_score,
        "normalization_note": normalization_note,
        "raw_applicable_score": raw_applicable_score,
        "applicable_max_score": applicable_max_score,
        "total_score": total_score,
        "total_score_display": total_score_display,
        "base_total_score": base_total,
        "score_delta": score_delta,
        "total_norm_status": total_norm_status,
        "total_norm_css": total_norm_css,
        "total_change_text": total_change_text,
        "total_change_css": total_change_css,
        # 统一等级字段（不再使用严重风险/高危预警）
        "risk_level_cn": total_norm_status,
        "risk_css": total_norm_css,
        "risk_status": total_norm_status,
        "fall_risk_score": fall_risk_score,
        "show_experimental_fall_risk": show_experimental_fall_risk,
        "rate_stepping_with_walk_ref": rate_stepping_with_walk_ref,
        "quiet_calibration_status": quiet_calibration_status,
        "quiet_calibration_css": quiet_calibration_css,
        "completed_action_count": completed_action_count,
        "applicable_action_count": applicable_action_count,
        "under_planned_actions": under_planned_actions,
        "completion_status_summary": completion_status_summary,
        "completion_status_css": completion_status_css,
        "action_completion_text": f"{completed_action_count}/{applicable_action_count} 项",
        "completed_trial_count": completed_trial_count,
        "total_trial_count": total_trial_count,
        "total_frames": total_frames,
        "actual_sample_rate_hz": actual_sample_rate_hz,
        "sls_cap_sec": sls_cap_sec,
        "dimensions": dims,
        "body_parts": enriched_parts,
        "action_metrics": am,
        "action_overview_rows": action_overview_rows,
        "table_rows": table_rows,
        "trial_summary_rows": trial_summary_rows,
        "gait_lr_rows": gait_lr_rows,
        "balance_rows": balance_rows,
        "abnormal_findings": abnormal_findings,
        "medical_advice": [],  # F1/F2：删除专业医学评估与营养建议模块
        "visuals": vis,
        "conclusions": conclusions,
        "recommendations": recommendations,
        "metric_definitions": metric_definitions,
        "history_sessions": history_sessions or [],
        "current_flat": cur_flat,
        "baseline_flat": base_flat,
    }
