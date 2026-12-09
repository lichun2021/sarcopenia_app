#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
保持现有 A4 宋体医学报告单风格的 HTML 渲染与高清 PDF 直接导出模块。

- 平台抬头：肌智神护 AI 平台
- 报告标题：肌少症智能分析报告
- 视觉规范：严格延续现有 .medical-report / .parameters-table / .evaluation-section /
           .history-section / .recommendations-section / .signature-section 医疗单样式
- 新增核心内容：医学人形分部位着色图（SVG）、双标准参数表（普通人标准 + 个人对比基准）、双参考线历史趋势图
- PDF 导出：优先调用 Windows 原生无头 Edge/Chrome 精确渲染为矢量 A4 PDF（独立临时配置目录不冲突），
           无浏览器时自动降级 ReportLab 原生中文 PDF。
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, Optional, Tuple
import uuid

from jinja2 import Environment, StrictUndefined

from assessment_engine.body_map_svg import render_human_body_svg
from assessment_engine.trend_charts import (
    render_dimension_comparison_chart,
    render_history_trend_charts,
)


REPORT_HTML_TEMPLATE = Environment(autoescape=True, undefined=StrictUndefined).from_string("""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>肌少症智能分析报告</title>
    <style>
        @page {
            size: A4 portrait;
            margin: 12mm 14mm;
        }
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        body {
            font-family: 'SimSun', '宋体', 'Microsoft YaHei', serif;
            font-size: 11pt;
            line-height: 1.5;
            color: #000000;
            background: #ffffff;
        }
        .medical-report {
            max-width: 210mm;
            margin: 0 auto;
            background: #ffffff;
            padding: 6mm 4mm;
        }

        /* 报告头部（保持现有风格） */
        .report-header {
            text-align: center;
            margin-bottom: 18px;
            border-bottom: 2px solid #000000;
            padding-bottom: 14px;
        }
        .report-number {
            text-align: right;
            font-size: 9.5pt;
            color: #333333;
            margin-bottom: 6px;
        }
        .hospital-name {
            font-size: 18pt;
            font-weight: bold;
            margin-bottom: 4px;
        }
        .report-title {
            font-size: 15.5pt;
            font-weight: bold;
            margin-bottom: 14px;
        }

        /* 患者信息头部（保持原有下划线两行式，永不截断） */
        .patient-info-header {
            margin-top: 10px;
            text-align: left;
        }
        .info-row {
            display: flex;
            justify-content: space-between;
            margin-bottom: 6px;
            border-bottom: 1px solid #dddddd;
            padding-bottom: 4px;
            gap: 14px;
        }
        .info-item {
            display: flex;
            gap: 4px;
            align-items: baseline;
            font-size: 9.8pt;
            white-space: nowrap;
        }
        .info-item.grow {
            flex: 1;
        }
        .info-item .label {
            font-weight: bold;
            white-space: nowrap;
        }
        .info-item .value {
            border-bottom: 1px solid #999999;
            padding: 0 4px 1px 4px;
            white-space: nowrap;
        }

        /* 医学人形分部位着色图区块 */
        .body-map-section {
            margin: 12px 0 14px 0;
            break-inside: avoid;
        }
        .section-header {
            font-size: 13pt;
            font-weight: bold;
            margin: 14px 0 8px 0;
            color: #222222;
            border-bottom: 2px solid #1976d2;
            padding-bottom: 4px;
            break-after: avoid;
            page-break-after: avoid;
        }

        /* 参数对比表格（严格保持原有黑框表格样式） */
        .parameters-table {
            width: 100%;
            border-collapse: collapse;
            margin: 12px 0 18px 0;
            border: 2px solid #000000;
            font-size: 9.8pt;
        }
        .parameters-table th,
        .parameters-table td {
            border: 1px solid #000000;
            padding: 6px 6px;
            text-align: center;
            vertical-align: middle;
        }
        .parameters-table th {
            background-color: #f5f5f5;
            font-weight: bold;
        }
        .parameter-name {
            background-color: #f9f9f9;
            font-weight: bold;
        }
        .abnormal-value {
            color: #dc3545;
            font-weight: bold;
        }
        .normal-value {
            color: #333333;
        }
        .status-normal {
            color: #28a745;
            font-weight: bold;
        }
        .status-warning {
            color: #d48806;
            font-weight: bold;
        }
        .status-missing {
            color: #777777;
            font-style: italic;
        }

        /* 评估结论样式（保持原有灰底圆角区块） */
        .evaluation-section {
            margin: 18px 0;
            padding: 14px 16px;
            background: #f8f9fa;
            border-radius: 6px;
            border: 1px solid #e2e6ea;
            break-inside: avoid;
        }
        .evaluation-title {
            font-size: 13pt;
            font-weight: bold;
            margin-bottom: 10px;
            color: #222222;
        }
        .evaluation-item {
            margin-bottom: 6px;
            line-height: 1.65;
            font-size: 10.5pt;
        }

        /* 评估历史与趋势图表（保持原有样式） */
        .history-section {
            margin: 22px 0;
        }
        .history-title {
            font-size: 14pt;
            font-weight: bold;
            text-align: center;
            margin-bottom: 12px;
            color: #222222;
            border-top: 2px solid #333333;
            border-bottom: 2px solid #333333;
            padding: 6px 0;
            break-after: avoid;
            page-break-after: avoid;
        }
        .chart-container {
            margin: 14px 0;
            text-align: center;
            break-inside: avoid;
        }
        .chart-title {
            font-size: 11pt;
            font-weight: bold;
            margin-bottom: 8px;
            color: #333333;
        }
        .chart-image {
            max-width: 100%;
            height: auto;
            border: 1px solid #dddddd;
            border-radius: 6px;
        }

        /* 康复改良建议样式（保持原有蓝左竖线风格） */
        .recommendations-section {
            margin: 20px 0;
        }
        .recommendations-title {
            font-size: 14pt;
            font-weight: bold;
            text-align: center;
            margin-bottom: 12px;
            color: #222222;
            border-top: 2px solid #333333;
            border-bottom: 2px solid #333333;
            padding: 6px 0;
            break-after: avoid;
            page-break-after: avoid;
        }
        .recommendation-item {
            margin-bottom: 8px;
            padding: 8px 12px;
            border-left: 4px solid #2196F3;
            background: #f8f9fa;
            break-inside: avoid;
        }
        .recommendation-category {
            font-weight: bold;
            color: #222222;
            margin-bottom: 3px;
            font-size: 10.5pt;
        }
        .recommendation-content {
            color: #444444;
            line-height: 1.55;
            font-size: 9.8pt;
        }

        /* 附录辅助说明与签名区块绑定不拆页，杜绝孤立签名落单页 */
        .report-footer-block {
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .footnote {
            margin-top: 10px;
            font-size: 8.8pt;
            color: #555555;
            line-height: 1.45;
        }

        /* 签名区域（保持原有三栏样式） */
        .signature-section {
            margin-top: 18px;
            display: flex;
            justify-content: space-around;
            break-inside: avoid;
        }
        .signature-item {
            text-align: center;
            font-size: 10.5pt;
        }
        .signature-line {
            width: 120px;
            height: 1px;
            border-bottom: 1px solid #333333;
            margin: 18px auto 5px;
        }
    </style>
</head>
<body>
    <div class="medical-report">
        <!-- 报告头部 -->
        <div class="report-header">
            <div class="report-number">报告编号：{{ report_no }} ｜ 协议版本：V2.0</div>
            <h1 class="hospital-name">肌智神护 AI 平台</h1>
            <h2 class="report-title">肌少症智能分析报告</h2>

            <div class="patient-info-header">
                <div class="info-row">
                    <div class="info-item"><span class="label">姓名：</span><span class="value">{{ patient.name }}</span></div>
                    <div class="info-item"><span class="label">性别：</span><span class="value">{{ patient.gender }}</span></div>
                    <div class="info-item"><span class="label">年龄：</span><span class="value">{{ patient.age }} 岁</span></div>
                    <div class="info-item"><span class="label">评估次序：</span><span class="value">第 {{ visit_number }} 次</span></div>
                    <div class="info-item"><span class="label">评估日期：</span><span class="value">{{ eval_date }}</span></div>
                </div>
                <div class="info-row">
                    <div class="info-item grow"><span class="label">对照标准：</span><span class="value">{{ compare_mode_desc }}</span></div>
                    <div class="info-item"><span class="label">静立基准：</span><span class="value">{{ baseline_load_desc }}</span></div>
                    <div class="info-item"><span class="label">综合评分：</span><span class="value {{ total_norm_css }}">{{ "%.1f"|format(total_score) }} / 100 分</span></div>
                </div>
            </div>
        </div>

        <!-- 医学人形分部位着色图 -->
        <div class="body-map-section">
            {{ body_svg|safe }}
        </div>

        <!-- 双标准核心参数对照表 -->
        <div class="section-header">一、下肢功能核心参数双标准对照表</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:12%;">评估动作</th>
                    <th style="width:18%;">核心参数</th>
                    <th style="width:13%;">说明/侧别</th>
                    <th style="width:12%;">本次数值</th>
                    <th style="width:14%;">普通人标准</th>
                    {% if has_baseline %}
                    <th style="width:12%;">{{ compared_label }}</th>
                    <th style="width:13%;">较基准变化</th>
                    {% else %}
                    <th style="width:18%;">达标状态</th>
                    {% endif %}
                    <th style="width:6%;">单位</th>
                </tr>
            </thead>
            <tbody>
                {% for row in table_rows %}
                <tr>
                    <td class="parameter-name">{{ row.action_name }}</td>
                    <td>{{ row.param_name }}</td>
                    <td>{{ row.side_info }}</td>
                    <td class="{{ row.current_css }}">{{ row.current_display }}</td>
                    <td>{{ row.normal_display }}</td>
                    {% if has_baseline %}
                    <td>{{ row.baseline_display }}</td>
                    <td class="{{ row.change_css }}">{{ row.change_text }}</td>
                    {% else %}
                    <td class="{{ row.normal_css }}">{{ row.normal_status }}</td>
                    {% endif %}
                    <td>{{ row.unit }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>

        <!-- 七维度得分对比图 -->
        <div class="chart-container">
            <img class="chart-image" src="data:image/png;base64,{{ dim_chart_b64 }}" alt="七维度功能得分对比">
        </div>

        <!-- 七维度评估结论 -->
        <div class="evaluation-section">
            <div class="evaluation-title">二、评估结论（双标准综合分析）：</div>
            {% for line in conclusions %}
            <div class="evaluation-item">{{ loop.index }}. {{ line }}</div>
            {% endfor %}
        </div>

        <!-- 评估历史与双基准改善趋势图 -->
        {% if trend_charts %}
        <div class="history-section">
            <div class="history-title">评估历史与康复改善趋势</div>
            {% for chart in trend_charts %}
            <div class="chart-container">
                <div class="chart-title">{{ chart.title }}</div>
                <img class="chart-image" src="data:image/png;base64,{{ chart.image_b64 }}" alt="{{ chart.title }}">
            </div>
            {% endfor %}
        </div>
        {% endif %}

        <!-- 个体化康复改良建议 -->
        <div class="recommendations-section">
            <div class="recommendations-title">肌少症下肢功能改良与康复建议</div>
            {% for rec in recommendations %}
            <div class="recommendation-item">
                <div class="recommendation-category">{{ loop.index }}. {{ rec.category }}</div>
                <div class="recommendation-content">{{ rec.content }}</div>
            </div>
            {% endfor %}
        </div>

        <!-- 辅助参考与签名区块（绑定防拆页） -->
        <div class="report-footer-block">
            <div class="footnote">
                <p><strong>【参考指标与说明】</strong>
                {% if sls_cop_note %}{{ sls_cop_note }} {% endif %}
                本报告基于单张柔性纤维足底压力传感垫（JQGY-YL-295，1650×900mm，45Hz）采集之大幅负荷变化信号，
                经自动边缘误踩过滤、空垫静默裁切与上/下垫路过脚步清洗后分析生成；
                五次坐站 12s 界值参考 AWGS 2019，单腿站立 5s 防跌倒警戒线参考 Vellas 1997（单侧计时上限 15s）。本结果供康复医师与临床团队辅助制定改良训练方案参考。</p>
            </div>

            <!-- 签名区域 -->
            <div class="signature-section">
                <div class="signature-item">
                    <div class="signature-line"></div>
                    <p>主治医师</p>
                </div>
                <div class="signature-item">
                    <div class="signature-line"></div>
                    <p>报告医师</p>
                </div>
                <div class="signature-item">
                    <div class="signature-line"></div>
                    <p>审核医师</p>
                </div>
            </div>
        </div>
    </div>
</body>
</html>
""")


def render_report_html(report_data: Dict[str, Any]) -> str:
    """将双标准报告数据模型渲染为完整离线 HTML 字符串。"""
    patient = report_data["patient"]
    session = report_data["session"]
    am = report_data["action_metrics"]
    quiet = am.get("quiet_stand") or {}
    sls = am.get("single_leg") or {}

    body_svg = render_human_body_svg(
        report_data["body_parts"],
        report_data["total_score"],
        report_data["total_change_text"],
    )
    dim_chart_b64 = render_dimension_comparison_chart(
        report_data["dimensions"],
        compared_session=report_data["compared_session"],
        compared_label=report_data["compared_label"],
    )
    trend_charts = render_history_trend_charts(
        history_sessions=report_data["history_sessions"],
        current_session=session,
        current_eval={
            "total_score": report_data["total_score"],
            "action_metrics": am,
        },
        compared_session=report_data["compared_session"],
        compared_label=report_data["compared_label"],
    )

    if quiet.get("baseline_total_load"):
        bl_desc = f"{float(quiet['baseline_total_load']):.0f}" + ("（轻扶）" if quiet.get("assisted") else "（独站）")
    else:
        bl_desc = "未标定"

    sls_cop_note = ""
    if sls.get("performed"):
        parts = []
        if sls.get("cop_left_path_mm") is not None:
            parts.append(f"左腿COP摆动路径 {sls['cop_left_path_mm']} mm / 面积 {sls['cop_left_area_mm2']} mm²")
        if sls.get("cop_right_path_mm") is not None:
            parts.append(f"右腿COP摆动路径 {sls['cop_right_path_mm']} mm / 面积 {sls['cop_right_area_mm2']} mm²")
        if parts:
            sls_cop_note = "单腿支撑脚 COP 参考（不计入主评分）：" + "；".join(parts) + "。"

    compare_mode = (
        f"普通人标准 + {report_data['compared_label']}"
        if report_data["has_baseline"]
        else "普通人标准（首次建档）"
    )
    eval_date = str(session.get("created_time") or datetime.now().isoformat())[:16].replace("T", " ")
    report_no = session.get("session_code") or f"RS-{uuid.uuid4().hex[:8]}"

    return REPORT_HTML_TEMPLATE.render(
        report_no=report_no,
        patient=patient,
        eval_date=eval_date,
        visit_number=session.get("visit_number", 1),
        compare_mode_desc=compare_mode,
        baseline_load_desc=bl_desc,
        total_score=report_data["total_score"],
        total_norm_css=report_data["total_norm_css"],
        body_svg=body_svg,
        table_rows=report_data["table_rows"],
        has_baseline=report_data["has_baseline"],
        compared_label=report_data["compared_label"],
        dim_chart_b64=dim_chart_b64,
        conclusions=report_data["conclusions"],
        trend_charts=trend_charts,
        recommendations=report_data["recommendations"],
        sls_cop_note=sls_cop_note,
    )


def _find_chromium_executable() -> Optional[str]:
    """定位 Windows 原生 Edge 或 Chrome，用于离线无头打印高质量矢量 A4 PDF。"""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.extend([
            os.path.join(local_app, r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(local_app, r"Google\Chrome\Application\chrome.exe"),
        ])
    for exe in candidates:
        if os.path.isfile(exe):
            return exe
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _convert_html_to_pdf_chromium(html_path: Path, pdf_path: Path, browser_exe: str) -> bool:
    """通过无头 Chromium 将本地 HTML 直接打印为矢量 A4 PDF（使用独立临时 Profile，不干扰用户浏览器）。"""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    uri = html_path.resolve().as_uri()
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    with tempfile.TemporaryDirectory(prefix="sarc_pdf_profile_") as user_data_dir:
        cmd = [
            browser_exe,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--allow-file-access-from-files",
            "--no-pdf-header-footer",
            f"--user-data-dir={user_data_dir}",
            f"--print-to-pdf={str(pdf_path.resolve())}",
            uri,
        ]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=45,
            creationflags=creationflags,
        )
        if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1024:
            return True
        # 兼容旧版 Edge 不识别 --headless=new 时降级为 --headless
        cmd[1] = "--headless"
        proc2 = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=45,
            creationflags=creationflags,
        )
        return proc2.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1024


def _fallback_reportlab_pdf(report_data: Dict[str, Any], pdf_path: Path) -> bool:
    """无 Edge/Chrome 环境下的 ReportLab 纯 Python 中文 A4 PDF 兜底渲染。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_name = "Helvetica"
    for font_file, sub_idx in [
        (r"C:\Windows\Fonts\simsun.ttc", 0),
        (r"C:\Windows\Fonts\msyh.ttc", 0),
        (r"C:\Windows\Fonts\simhei.ttf", None),
    ]:
        if os.path.isfile(font_file):
            try:
                if sub_idx is not None:
                    pdfmetrics.registerFont(TTFont("CNFont", font_file, subfontIndex=sub_idx))
                else:
                    pdfmetrics.registerFont(TTFont("CNFont", font_file))
                font_name = "CNFont"
                break
            except Exception:
                continue

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(pdf_path), pagesize=A4, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    title_style = ParagraphStyle("title", fontName=font_name, fontSize=16, leading=22, alignment=1)
    h2_style = ParagraphStyle("h2", fontName=font_name, fontSize=12, leading=18, spaceBefore=10, spaceAfter=6)
    body_style = ParagraphStyle("body", fontName=font_name, fontSize=9.5, leading=14)

    patient = report_data["patient"]
    story = [
        Paragraph("肌智神护 AI 平台", title_style),
        Paragraph("肌少症智能分析报告", title_style),
        Spacer(1, 8),
        Paragraph(
            f"姓名：{patient['name']} ｜ 性别：{patient['gender']} ｜ 年龄：{patient['age']}岁 ｜ "
            f"综合评分：{report_data['total_score']:.1f}/100 分 ｜ 对比基准：{report_data['compared_label']}",
            body_style,
        ),
        Spacer(1, 10),
        Paragraph("一、核心参数双标准对照表", h2_style),
    ]

    if report_data["has_baseline"]:
        data = [["动作", "参数", "本次", "普通人标准", "对比基准", "变化", "单位"]]
        for r in report_data["table_rows"]:
            data.append([r["action_name"], r["param_name"], r["current_display"], r["normal_display"],
                         r["baseline_display"], r["change_text"], r["unit"]])
    else:
        data = [["动作", "参数", "本次", "普通人标准", "状态", "单位"]]
        for r in report_data["table_rows"]:
            data.append([r["action_name"], r["param_name"], r["current_display"], r["normal_display"],
                         r["normal_status"], r["unit"]])

    tbl = Table(data, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font_name),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("GRID", (0, 0), (-1, -1), 0.6, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
    ]))
    story.append(tbl)
    story.append(Paragraph("二、评估结论", h2_style))
    for idx, line in enumerate(report_data["conclusions"], 1):
        story.append(Paragraph(f"{idx}. {line}", body_style))
    story.append(Paragraph("三、肌少症康复改良建议", h2_style))
    for idx, rec in enumerate(report_data["recommendations"], 1):
        story.append(Paragraph(f"{idx}. {rec['category']}：{rec['content']}", body_style))

    doc.build(story)
    return pdf_path.is_file() and pdf_path.stat().st_size > 512


def export_session_pdf_report(
    report_data: Dict[str, Any],
    output_dir: Optional[str | Path] = None,
    keep_html: bool = True,
) -> Tuple[str, Optional[str]]:
    """
    渲染并导出正式 A4 PDF 报告（同时可选保存离线 HTML 备份）。
    返回：(pdf_path_str, html_path_str_or_none)。
    """
    now = datetime.now()
    base_dir = Path(output_dir) if output_dir else (Path.cwd() / "tmp" / now.strftime("%Y-%m-%d") / "reports")
    base_dir.mkdir(parents=True, exist_ok=True)

    raw_name = str(report_data["patient"].get("name") or "患者")
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw_name).strip(". ")[:48] or "患者"
    visit = report_data["session"].get("visit_number", 1)
    stem = f"{safe_name}-第{visit}次评估报告-{now:%Y%m%d_%H%M%S}-{uuid.uuid4().hex[:6]}"
    html_path = base_dir / f"{stem}.html"
    pdf_path = base_dir / f"{stem}.pdf"

    html_content = render_report_html(report_data)
    html_path.write_text(html_content, encoding="utf-8")

    pdf_ok = False
    browser_exe = _find_chromium_executable()
    if browser_exe:
        try:
            pdf_ok = _convert_html_to_pdf_chromium(html_path, pdf_path, browser_exe)
        except Exception:
            pdf_ok = False

    if not pdf_ok:
        pdf_ok = _fallback_reportlab_pdf(report_data, pdf_path)

    if not pdf_ok:
        raise RuntimeError("PDF 报告导出失败：未能通过 Edge/Chrome 或 ReportLab 生成有效 PDF")

    saved_html = str(html_path.resolve())
    if not keep_html:
        html_path.unlink(missing_ok=True)
        saved_html = None

    return str(pdf_path.resolve()), saved_html
