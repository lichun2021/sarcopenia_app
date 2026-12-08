#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 双标准灵活对比与肌少症康复改良建议引擎：
  - 标准一：普通人参考标准（衡量距正常功能的差距）
  - 标准二：个人对比基准（第1次评估仅对照普通人标准；第2次及以后默认对比“上一次评估”，支持手动切换为“首次评估 T0”或任意历史次）
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from assessment_protocol import NORMAL_REFERENCES, NormalReference


def _eval_normal_status(value: Optional[float], ref: NormalReference) -> Tuple[str, str]:
    """返回 (中文达标状态, CSS 类名)。"""
    if value is None:
        return "未测(0分)", "status-missing"
    if ref.direction == "lower":
        if value <= ref.high:
            return "达到普通人标准", "status-normal"
        if value <= ref.high * 1.20:
            return "接近普通人标准", "status-warning"
        return "低于普通人标准", "abnormal-value"
    if ref.direction == "higher":
        if value >= ref.low:
            return "达到普通人标准", "status-normal"
        if value >= ref.low * 0.75:
            return "接近普通人标准", "status-warning"
        return "低于普通人标准", "abnormal-value"
    if ref.direction in ("range", "target_50"):
        if ref.low <= value <= ref.high:
            return "达到普通人标准", "status-normal"
        margin = (ref.high - ref.low) * 0.5
        if (ref.low - margin) <= value <= (ref.high + margin):
            return "轻度偏离", "status-warning"
        return "偏离普通人标准", "abnormal-value"
    return "参考", "normal-value"


def _eval_baseline_change(
    current: Optional[float],
    baseline: Optional[float],
    ref: NormalReference,
) -> Dict[str, Any]:
    """对比个人历史基准，返回变化量、正向改善率、箭头与状态标签。"""
    if current is None and baseline is None:
        return {"text": "均未测", "arrow": "", "css_class": "status-missing", "status": "missing"}
    if current is None:
        return {"text": "本次未测(0分) ↓", "arrow": "↓", "css_class": "abnormal-value", "status": "declined"}
    if baseline is None:
        return {"text": "首次完成 ↑", "arrow": "↑", "css_class": "status-normal", "status": "improved_major"}

    delta = current - baseline
    if ref.direction == "lower":
        # 数值越小越好（如坐站时间、双支撑占比、支撑依赖、节律CV）；以基准与正常界值较大者作尺度，避免 0%→2% 被过度放大
        scale = max(abs(baseline), float(ref.high or 10.0), 1.0)
        improve_pct = ((baseline - current) / scale) * 100.0
    elif ref.direction == "higher":
        # 数值越大越好（如总分、到位率、单腿时间）
        scale = max(abs(baseline), float(ref.low or 5.0), 1.0)
        improve_pct = ((current - baseline) / scale) * 100.0
    elif ref.direction == "target_50":
        # 越接近 50% 越好
        old_err = abs(baseline - 50.0)
        new_err = abs(current - 50.0)
        if old_err <= 1.0 and new_err <= 1.0:
            improve_pct = 0.0
        else:
            improve_pct = ((old_err - new_err) / max(old_err, 5.0)) * 100.0
    else:
        # 区间型（如步频 95~125）：距离区间中心/边界越近越好
        center = 0.5 * ((ref.low or 0.0) + (ref.high or 0.0))
        old_err = 0.0 if (ref.low <= baseline <= ref.high) else abs(baseline - center)
        new_err = 0.0 if (ref.low <= current <= ref.high) else abs(current - center)
        if old_err == 0.0 and new_err == 0.0:
            improve_pct = 0.0
        else:
            improve_pct = ((old_err - new_err) / max(old_err, 10.0)) * 100.0

    sign = "+" if delta > 0 else ""
    delta_str = f"{sign}{delta:.1f}"

    # 若两次均处于正常达标区间且波动极小，归为“维持达标/基本持平”，避免 0.0%→1.8% 误报回落
    cur_norm, _ = _eval_normal_status(current, ref)
    base_norm, _ = _eval_normal_status(baseline, ref)
    if (
        improve_pct < -5.0
        and cur_norm == "达到普通人标准"
        and base_norm == "达到普通人标准"
        and ref.direction == "lower"
        and abs(delta) <= max(2.5, (ref.high or 10.0) * 0.25)
    ):
        return {"text": f"{delta_str}（维持达标 →）", "arrow": "→", "css_class": "status-normal", "status": "stable", "delta": round(delta, 2), "improve_pct": round(improve_pct, 1)}

    if improve_pct >= 15.0:
        return {"text": f"{delta_str}（明显改善 ↑）", "arrow": "↑", "css_class": "status-normal", "status": "improved_major", "delta": round(delta, 2), "improve_pct": round(improve_pct, 1)}
    if improve_pct >= 5.0:
        return {"text": f"{delta_str}（稳步改善 ↗）", "arrow": "↗", "css_class": "status-normal", "status": "improved", "delta": round(delta, 2), "improve_pct": round(improve_pct, 1)}
    if improve_pct > -5.0:
        return {"text": f"{delta_str}（基本持平 →）", "arrow": "→", "css_class": "normal-value", "status": "stable", "delta": round(delta, 2), "improve_pct": round(improve_pct, 1)}
    return {"text": f"{delta_str}（略有回落 ↓）", "arrow": "↓", "css_class": "abnormal-value", "status": "declined", "delta": round(delta, 2), "improve_pct": round(improve_pct, 1)}


def _extract_flat_metrics(eval_result: Dict[str, Any]) -> Dict[str, Optional[float]]:
    am = eval_result.get("action_metrics", {})
    sts = am.get("sit_to_stand", {})
    hr = am.get("heel_raise", {})
    sls = am.get("single_leg", {})
    step = am.get("stepping", {})
    return {
        "total_score": eval_result.get("total_score"),
        "sts_total_time": sts.get("total_time_sec") if sts.get("performed") else None,
        "sts_left_ratio": sts.get("left_load_ratio") if sts.get("performed") else None,
        "hr_completion_rate": hr.get("completion_rate_pct") if hr.get("performed") else None,
        "hr_rhythm_cv": hr.get("rhythm_cv_pct") if hr.get("performed") else None,
        "hr_forefoot_left_ratio": hr.get("forefoot_left_ratio") if hr.get("performed") else None,
        "hr_fatigue_drop": hr.get("fatigue_drop_pct") if hr.get("performed") else None,
        "sls_best_left": sls.get("best_left_sec") if sls.get("left_performed") else None,
        "sls_best_right": sls.get("best_right_sec") if sls.get("right_performed") else None,
        "sls_best_mean": sls.get("best_mean_sec") if sls.get("performed") else None,
        "sls_symmetry_ratio": sls.get("symmetry_ratio_pct") if (sls.get("left_performed") and sls.get("right_performed")) else None,
        "step_cadence": step.get("cadence_spm") if step.get("performed") else None,
        "step_double_support_pct": step.get("double_support_pct") if step.get("performed") else None,
        "step_symmetry_error": step.get("symmetry_error_pct") if step.get("performed") else None,
        "step_rhythm_cv": step.get("rhythm_cv_pct") if step.get("performed") else None,
        "avg_support_ratio": am.get("avg_support_ratio_pct"),
    }


def _extract_flat_from_session_record(session: Dict[str, Any]) -> Dict[str, Optional[float]]:
    return _extract_flat_metrics({
        "total_score": session.get("total_score"),
        "action_metrics": session.get("action_metrics") or {},
    })


def build_dual_standard_report_data(
    patient: Dict[str, Any],
    current_session: Dict[str, Any],
    eval_result: Dict[str, Any],
    compared_session: Optional[Dict[str, Any]] = None,
    compared_label: Optional[str] = None,
    history_sessions: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    生成报告所需的完整双标准数据模型：
      - 首次评估（compared_session is None）：仅展示普通人标准
      - 复评（compared_session is not None）：展示 普通人标准 + 所选个人对比基准（默认上次 / 可选 T0 或任意次）
    """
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
        resolved_label = "首次建档（仅普通人标准）"

    # 1. 参数表行（严格对应 4 大动作 + 支撑依赖）
    am = eval_result["action_metrics"]
    sts = am["sit_to_stand"]
    hr = am["heel_raise"]
    sls = am["single_leg"]
    step = am["stepping"]

    row_specs = [
        ("坐站起立", "sts_total_time", f"完成 {sts['completed_reps']}/5 次" if sts["performed"] else "未测(0分)"),
        ("坐站起立", "sts_left_ratio", "左 / 右" if sts["performed"] else "未测(0分)"),
        ("提踵", "hr_completion_rate", f"到位 {hr['achieved_reps']}/10 次" if hr["performed"] else "未测(0分)"),
        ("提踵", "hr_rhythm_cv", f"共 {hr['trial_count']} 组" if hr["performed"] else "未测(0分)"),
        ("提踵", "hr_forefoot_left_ratio", "左 / 右前掌" if hr["performed"] else "未测(0分)"),
        ("提踵", "hr_fatigue_drop", "第2组较第1组" if (hr["performed"] and hr.get("has_two_groups")) else ("单组估算" if hr["performed"] else "未测(0分)")),
        ("单腿站立", "sls_best_left", "左脚支撑" if sls.get("left_performed") else "未测(0分)"),
        ("单腿站立", "sls_best_right", "右脚支撑" if sls.get("right_performed") else "未测(0分)"),
        ("单腿站立", "sls_symmetry_ratio", "左右对称" if (sls.get("left_performed") and sls.get("right_performed")) else "单侧/未测"),
        ("原地踏步", "step_cadence", f"{step['step_count']} 步/{step['duration_sec']:.0f}s" if step["performed"] else "未测(0分)"),
        ("原地踏步", "step_double_support_pct", "动态平衡" if step["performed"] else "未测(0分)"),
        ("原地踏步", "step_symmetry_error", "左 vs 右支撑" if step["performed"] else "未测(0分)"),
        ("原地踏步", "step_rhythm_cv", "步间节律" if step["performed"] else "未测(0分)"),
        ("综合支撑", "avg_support_ratio", "各动作均值" if cur_flat["avg_support_ratio"] is not None else "未测"),
    ]

    table_rows: List[Dict[str, Any]] = []
    for action_name, key, side_info in row_specs:
        ref = NORMAL_REFERENCES[key]
        cur_val = cur_flat.get(key)
        norm_status, norm_css = _eval_normal_status(cur_val, ref)

        if key == "sts_total_time" and sts["performed"] and sts.get("completed_reps", 0) < sts.get("target_reps", 5):
            norm_status = f"未满5次({sts['completed_reps']}/{sts['target_reps']}次)"
            norm_css = "status-warning"

        if cur_val is None:
            cur_display = "未测 (0分)"
        elif key in ("sts_left_ratio", "hr_forefoot_left_ratio"):
            cur_display = f"{cur_val:.1f}% / {100.0 - cur_val:.1f}%"
        else:
            cur_display = f"{cur_val:.1f}"

        if has_baseline:
            base_val = base_flat.get(key)
            if base_val is None:
                base_display = "未测"
            elif key in ("sts_left_ratio", "hr_forefoot_left_ratio"):
                base_display = f"{base_val:.1f}% / {100.0 - base_val:.1f}%"
            else:
                base_display = f"{base_val:.1f}"
            change = _eval_baseline_change(cur_val, base_val, ref)
            # 坐站次数不同时不可仅按原始耗时变短判定“改善”（例如 2次 3.5s 不应判定优于 3次 4.8s）
            if key == "sts_total_time" and sts["performed"]:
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
            "param_name": ref.label,
            "side_info": side_info,
            "current_display": cur_display,
            "current_css": norm_css,
            "normal_display": ref.display_text,
            "normal_status": norm_status,
            "normal_css": norm_css,
            "baseline_display": base_display,
            "change_text": change["text"],
            "change_arrow": change["arrow"],
            "change_css": change["css_class"],
            "unit": ref.unit,
        })

    # 2. 综合总分 & 人形图部位变化箭头（用于 SVG 人形图标注改善方向）
    total_score = eval_result["total_score"]
    total_ref = NORMAL_REFERENCES["total_score"]
    total_norm_status, total_norm_css = _eval_normal_status(total_score, total_ref)
    if has_baseline and compared_session.get("total_score") is not None:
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
    else:
        base_total = None
        score_delta = None
        total_change_text = "首次建档（已作为后续改善对照参考）"
        total_change_css = "normal-value"

    # 为人形图各部位补充较对比基准的 Δ 箭头
    base_parts = (compared_session.get("body_part_scores") or {}) if has_baseline else {}
    enriched_parts: Dict[str, Dict[str, Any]] = {}
    for pkey, pdata in eval_result["body_parts"].items():
        item = dict(pdata)
        if has_baseline and pkey in base_parts:
            bp = base_parts[pkey]
            if not item["missing"] and bp.get("missing"):
                item["trend_arrow"] = "↑"
                item["trend_text"] = "新增完成↑"
            elif item["missing"] and not bp.get("missing"):
                item["trend_arrow"] = "↓"
                item["trend_text"] = "本次缺失↓"
            elif not item["missing"]:
                dp = round(item["score"] - float(bp.get("score", 0.0)), 1)
                if dp >= 1.0:
                    item["trend_arrow"] = "↑"
                    item["trend_text"] = f"+{dp:.1f}↑"
                elif dp <= -1.0:
                    item["trend_arrow"] = "↓"
                    item["trend_text"] = f"{dp:.1f}↓"
                else:
                    item["trend_arrow"] = "→"
                    item["trend_text"] = "持平"
            else:
                item["trend_arrow"] = ""
                item["trend_text"] = "缺失"
        else:
            item["trend_arrow"] = ""
            item["trend_text"] = ""
        enriched_parts[pkey] = item

    # 3. 七维度评估结论（双标准叙述）
    dims = eval_result["dimensions"]
    base_dims = (compared_session.get("dimension_scores") or {}) if has_baseline else {}
    conclusions: List[str] = []

    if has_baseline and base_total is not None:
        conclusions.append(
            f"总体功能评估：本次综合评分 {total_score:.1f} / 100 分（{total_norm_status}，普通人达标线 ≥80 分）；"
            f"较对比基准【{resolved_label}】的 {base_total:.1f} 分变化 {total_change_text}。"
        )
    else:
        conclusions.append(
            f"总体功能评估：本次为首次建档测试，综合评分 {total_score:.1f} / 100 分（{total_norm_status}，普通人达标线 ≥80 分），"
            f"本次数据已存档，后续复评将同时对照普通人标准与个人历史基准量化改善。"
        )

    if am["missing_actions"]:
        conclusions.append(
            f"未测/缺失项提示：本次评估跳过【{'、'.join(am['missing_actions'])}】，对应部位及维度按 0 分计入（人形图中灰色虚线区域），"
            "待下肢体能与平衡提升后可逐步纳入评估。"
        )

    for dkey, d in dims.items():
        if d["missing"]:
            continue
        delta_note = ""
        if has_baseline and dkey in base_dims:
            old_s = float(base_dims[dkey].get("score", 0.0))
            diff = round(d["score"] - old_s, 1)
            if diff >= 0.8:
                delta_note = f"，较{resolved_label}提升 +{diff:.1f} 分 ↑"
            elif diff <= -0.8:
                delta_note = f"，较{resolved_label}回落 {diff:.1f} 分 ↓"
            else:
                delta_note = f"，较{resolved_label}基本持平"
        conclusions.append(
            f"{d['label']}：得分 {d['score']:.1f} / {d['max_score']:.0f} 分（状态：{score_label_cn(d['tier'])}）"
            + delta_note + "。"
        )

    # 4. 确诊肌少症个体化改良建议
    recommendations = _build_rehab_recommendations(eval_result, cur_flat, has_baseline, base_total, total_score)

    return {
        "patient": patient,
        "session": current_session,
        "compared_session": compared_session,
        "has_baseline": has_baseline,
        "compared_label": resolved_label,
        "total_score": total_score,
        "base_total_score": base_total,
        "score_delta": score_delta,
        "total_norm_status": total_norm_status,
        "total_norm_css": total_norm_css,
        "total_change_text": total_change_text,
        "total_change_css": total_change_css,
        "dimensions": dims,
        "body_parts": enriched_parts,
        "action_metrics": am,
        "table_rows": table_rows,
        "conclusions": conclusions,
        "recommendations": recommendations,
        "history_sessions": history_sessions or [],
        "current_flat": cur_flat,
        "baseline_flat": base_flat,
    }


def score_label_cn(tier: str) -> str:
    return {"missing": "缺失(0分)", "weak": "偏弱，需重点改良", "moderate": "待改善", "good": "良好"}.get(tier, "参考")


def _build_rehab_recommendations(
    eval_result: Dict[str, Any],
    cur_flat: Dict[str, Optional[float]],
    has_baseline: bool,
    base_total: Optional[float],
    total_score: float,
) -> List[Dict[str, str]]:
    dims = eval_result["dimensions"]
    am = eval_result["action_metrics"]
    recs: List[Dict[str, str]] = []

    if dims["lower_limb_strength"]["ratio"] < 0.80:
        sts_t = cur_flat.get("sts_total_time")
        sts_info = am.get("sit_to_stand") or {}
        hr_r = cur_flat.get("hr_completion_rate")
        detail = []
        if sts_t is None:
            detail.append("本次未完成坐站起立，建议在安全扶手保护下从高位坐椅辅助起坐训练起步。")
        elif sts_info.get("completed_reps", 5) < sts_info.get("target_reps", 5):
            detail.append(f"本次坐站起立仅完成 {sts_info.get('completed_reps')}/{sts_info.get('target_reps', 5)} 次，提示股四头肌抗阻耐力不足，建议每日进行分段辅助起坐训练并逐步增至连续 5 次。")
        elif sts_t >= 12.0:
            detail.append(f"5 次坐站耗时 {sts_t:.1f}s（高于 AWGS 2019 参考界值 12s），建议每日进行 2–3 组、每组 8–10 次控制节奏的坐站抗阻训练，逐步减少手扶借力。")
        if hr_r is None:
            detail.append("本次未执行提踵测试，建议在扶墙/桌保护下从低次数慢速抬脚跟起步，逐步强化小腿腓肠肌力量（注意仅抬脚跟不做抬脚尖）。")
        elif hr_r < 90.0:
            detail.append("提踵足跟离地到位率仍有提升空间，建议扶墙/桌进行慢抬快停（顶峰停顿 1–2 秒）小腿腓肠肌强化训练，注意仅抬脚跟不做抬脚尖。")
        recs.append({"category": "下肢抗阻力量改良（大腿与小腿肌群）", "content": " ".join(detail) or "继续循序渐进强化大腿与小腿力量训练。"})

    if dims["static_balance"]["ratio"] < 0.80:
        if not am["single_leg"]["performed"]:
            msg = "本次跳过单腿站立（静态平衡记 0 分），提示单足支撑能力较弱。建议先在双手轻扶稳固桌椅旁练习重心左右转移与短时抬脚（2–3 秒起），有家属/治疗师站于非扶手侧保护。"
        else:
            l_s = cur_flat.get("sls_best_left") or 0.0
            r_s = cur_flat.get("sls_best_right") or 0.0
            msg = f"单腿较佳保持时间左 {l_s:.1f}s / 右 {r_s:.1f}s，建议在单手扶桌保护下进行单腿静态平衡递增训练（目标逐步突破 5s 安全线并向 15s 进阶），重点加强较弱一侧。"
        recs.append({"category": "静态平衡与防跌倒训练", "content": msg})

    if dims["dynamic_balance"]["ratio"] < 0.80 or dims["gait_rhythm"]["ratio"] < 0.80:
        ds = cur_flat.get("step_double_support_pct")
        if ds is None:
            msg = "本次未完成原地踏步，建议在稳固扶手支撑下进行低幅度原地交替抬脚训练，每次 15–30 秒，建立安全步态节律。"
        else:
            msg = f"原地踏步双脚同时着地占比 {ds:.1f}%（普通人标准 ≤25%），提示动态重心转换偏保守。建议配合节拍器（95–110 步/分）进行原地踏步与侧向重心转移训练，缩短双支撑滞留时间。"
        recs.append({"category": "动态平衡与步态节律优化", "content": msg})

    if dims["bilateral_symmetry"]["ratio"] < 0.80:
        recs.append({
            "category": "左右下肢承重均衡纠正",
            "content": "多动作监测提示双侧承重或支撑时间存在不对称，日常起坐与踏步时可借助镜面反馈有意识向较弱侧均匀分配体重，配合单侧下肢针对性闭链肌力练习。",
        })

    if dims["support_independence"]["ratio"] < 0.80 and cur_flat.get("avg_support_ratio") is not None:
        recs.append({
            "category": "逐步降低手扶支撑依赖",
            "content": f"本次动作平均手扶分担约 {cur_flat['avg_support_ratio']:.1f}% 体重，可在确保安全保护的前提下按“双手扶 → 单手扶 → 轻触 → 无扶”阶梯逐步降低上肢代偿。",
        })

    if has_baseline and base_total is not None and total_score >= base_total + 2.0:
        recs.append({
            "category": "阶段性康复正向反馈与复评计划",
            "content": f"本次综合评分较对比基准提升 +{total_score - base_total:.1f} 分，说明近期康复干预已见成效！建议保持当前训练频次并配合足量优质蛋白营养支持，4 周后在相同传感垫标准流程下复评追踪。",
        })
    else:
        recs.append({
            "category": "营养支持与复评追踪建议",
            "content": "肌少症功能改良需“抗阻运动 + 蛋白质/维生素D营养”协同进行。建议每 2–4 周复评一次，复评报告将自动对比本次与首次基线（T0），客观量化康复进步幅度。",
        })

    return recs
