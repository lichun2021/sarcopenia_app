#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
桌面端进程内本地评估分析与 PDF 报告导出任务（在后台工作线程执行）。

无需任何本地 HTTP/FastAPI 服务，直接调用 assessment_engine 完成：
  1. 加载本次会话所有已完成试次并计算 7 维度 100 分 + 医学人形部位得分
  2. 写回 SQLite 结构化评分与指标（供后续历次对比与趋势图）
  3. 自动或按用户指定加载对比基准（第1次仅对照参考值；复评默认对比“上一次”，可手选 T0 或任意次）
  4. 渲染 A4 宋体医疗报告并直接导出高清矢量 PDF
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional, Tuple

from assessment_database import AssessmentDatabase
from assessment_engine.comparator import build_dual_standard_report_data
from assessment_engine.pdf_report import export_session_pdf_report
from assessment_engine.report_visuals import build_session_report_visuals
from assessment_engine.scorer import evaluate_session_trials


def run_local_session_analysis(
    db: AssessmentDatabase,
    session_id: int,
    compared_session_id: Optional[int] = None,
    compared_label: Optional[str] = None,
    use_default_comparison: bool = True,
    cancel: Optional[threading.Event] = None,
    progress: Optional[Callable[[str, Optional[float]], None]] = None,
    output_dir: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """
    执行整次会话分析并输出正式 PDF 文件。
    返回：(report_data, pdf_path)。
    """
    def check_cancelled():
        if cancel is not None and cancel.is_set():
            raise InterruptedError("已取消生成报告")

    def notify(msg: str, pct: Optional[float]):
        if progress is not None:
            progress(msg, pct)

    check_cancelled()
    notify("正在加载评估会话与试次数据...", 10)
    session = db.get_session_by_id(session_id)
    if not session:
        raise ValueError(f"未找到评估会话（ID={session_id}）")
    patient = db.get_patient_by_id(session["patient_id"])
    if not patient:
        raise ValueError("未找到该会话关联的患者档案")
    trials = db.get_session_trials(session_id)
    if not any(t["status"] in ("completed", "attempted_incomplete") for t in trials):
        raise ValueError("本次评估尚无有效的采集数据，无法生成报告")

    check_cancelled()
    notify("正在分析足底压力信号并计算七维度评分...", 35)
    eval_result = evaluate_session_trials(trials, session_info=session)

    # 持久化本次结构化分析结果，确保后续历次复评可直接引用
    quiet = eval_result["action_metrics"].get("quiet_stand") or {}
    db.save_session_analysis(
        session_id=session_id,
        total_score=eval_result["total_score"],
        dimension_scores=eval_result["dimensions"],
        body_part_scores=eval_result["body_parts"],
        action_metrics=eval_result["action_metrics"],
        baseline_total_load=quiet.get("baseline_total_load") or session.get("baseline_total_load"),
        evaluation_complete=eval_result["evaluation_complete"],
        applicable_actions_count=eval_result["action_metrics"].get("applicable_action_count", 4),
    )
    # 同步刷新会话快照
    session = db.get_session_by_id(session_id)

    check_cancelled()
    notify("正在比对参考值与个人历史基准...", 60)
    history_before = db.get_comparable_history_sessions(patient["id"], session_id)
    # 趋势图仅纳入截至当前评估次序为止的历史记录，不混入晚于本次的后续复评刻度
    all_history = [
        s for s in db.get_patient_completed_sessions(patient["id"], ascending=True)
        if s["id"] == session_id or (s["visit_number"] <= session["visit_number"] and s["id"] < session_id)
    ]

    compared_session = None
    resolved_label = compared_label
    if compared_session_id is not None:
        compared_session = db.get_session_by_id(compared_session_id)
        if compared_session and not resolved_label:
            v = compared_session.get("visit_number", 1)
            d = str(compared_session.get("created_time", ""))[:10]
            resolved_label = f"首次测试 T0 ({d})" if v == 1 else f"第{v}次评估 ({d})"
    elif use_default_comparison and history_before:
        # 默认对比上一次有效评估
        compared_session = history_before[0]
        v = compared_session.get("visit_number", 1)
        d = str(compared_session.get("created_time", ""))[:10]
        resolved_label = f"上次/首次T0 ({d})" if v == 1 else f"上次评估 第{v}次 ({d})"

    # 若被选中的历史对比会话尚未缓存结构化评分，自动补算
    if compared_session is not None and not compared_session.get("action_metrics"):
        old_trials = db.get_session_trials(compared_session["id"])
        if any(t["status"] in ("completed", "attempted_incomplete") for t in old_trials):
            old_eval = evaluate_session_trials(old_trials, session_info=compared_session)
            db.save_session_analysis(
                session_id=compared_session["id"],
                total_score=old_eval["total_score"],
                dimension_scores=old_eval["dimensions"],
                body_part_scores=old_eval["body_parts"],
                action_metrics=old_eval["action_metrics"],
                evaluation_complete=old_eval["evaluation_complete"],
                applicable_actions_count=old_eval["action_metrics"].get("applicable_action_count", 4),
            )
            compared_session = db.get_session_by_id(compared_session["id"])
            all_history = [
                s for s in db.get_patient_completed_sessions(patient["id"], ascending=True)
                if s["id"] == session_id or (s["visit_number"] <= session["visit_number"] and s["id"] < session_id)
            ]

    check_cancelled()
    notify("正在生成足底压力热力图、COP 轨迹与动作波形...", 72)
    visuals = build_session_report_visuals(trials, eval_result["action_metrics"], session=session)

    report_data = build_dual_standard_report_data(
        patient=patient,
        current_session=session,
        eval_result=eval_result,
        compared_session=compared_session,
        compared_label=resolved_label,
        history_sessions=all_history,
        trials=trials,
        visuals=visuals,
    )

    check_cancelled()
    notify("正在渲染后视图人形与导出 A4 PDF 报告...", 82)
    pdf_path, html_path = export_session_pdf_report(
        report_data,
        output_dir=output_dir,
        keep_html=False,
        cancel=cancel,
    )

    check_cancelled()
    notify("正在保存报告索引...", 95)
    db.save_session_report(
        session_id=session_id,
        pdf_path=pdf_path,
        compared_session_id=compared_session["id"] if compared_session else None,
        compared_label=report_data["compared_label"],
        html_path=html_path,
        summary={
            "total_score": report_data["total_score"],
            "compared_label": report_data["compared_label"],
            "total_change_text": report_data["total_change_text"],
        },
    )
    notify("PDF 报告生成完成", 100)
    return report_data, pdf_path
