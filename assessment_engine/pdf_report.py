#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 双下肢功能动作评估报告（A4 宋体十模块合规版）离线 HTML 渲染与高清 PDF 导出模块。

严格对应十模块结构：
  1. 报告抬头（双下肢功能动作评估报告 ｜ 协议版本 V2.0 ｜ 报告编号）
  2. 基本信息（姓名、性别、年龄、体重、评估分型、术后信息、评估次序、日期、科室、操作人员）
  3. 评估完成情况（静立标定状态、完成动作 X/4 或 X/3、四动作状态/支撑方式/汇总规则、分项试次明细）
  4. 核心结果（多动作左右/患健侧对比表、核心参数对照表含参考值与出处、平衡与 COP 辅助参考表）
  5. 维度评分（唯一七维度 100 分体系、后视图人形图、七维度对比图、综合评估结论）
  6. 足底压力分布（静立热力图 + 客观三区文字特征，无诊断性表述）
  7. 动作波形（每个已完成动作独立完整时间轴波形图）
  8. 复评对比（第 2 次评估起展示双参考线历史趋势图）
  9. 训练建议（下肢功能训练建议，仅供参考、须由医师确认，严格规则触发、无处方/营养词）
 10. 说明与免责（科研免责声明、参考值文献来源、硬件实测参数、完整 64 位 SHA-256 校验码、签名栏）
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, Optional, Tuple
import uuid

from jinja2 import Environment, StrictUndefined

from app_runtime import get_reports_storage_dir
from assessment_engine.body_map_svg import render_human_body_svg
from assessment_engine.trend_charts import (
    render_dimension_comparison_chart,
    render_history_trend_charts,
)
from security_utils import compute_report_integrity_code, sanitize_filename


REPORT_HTML_TEMPLATE = Environment(autoescape=True, undefined=StrictUndefined).from_string("""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>双下肢功能动作评估报告</title>
    <style>
        @page {
            size: A4 portrait;
            margin: 10mm 11mm;
        }
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        body {
            font-family: 'SimSun', '宋体', 'Microsoft YaHei', serif;
            font-size: 9.8pt;
            line-height: 1.44;
            color: #000000;
            background: #ffffff;
        }
        .medical-report {
            max-width: 210mm;
            margin: 0 auto;
            background: #ffffff;
            padding: 1mm 2mm;
        }

        /* 模块 1 & 2：报告抬头与基本信息 */
        .report-header {
            text-align: center;
            margin-bottom: 10px;
            border-bottom: 2px solid #000000;
            padding-bottom: 8px;
        }
        .report-number {
            text-align: right;
            font-size: 8.8pt;
            color: #333333;
            margin-bottom: 3px;
        }
        .platform-name {
            font-size: 13pt;
            font-weight: bold;
            color: #1f3b5c;
            letter-spacing: 1px;
            margin-bottom: 2px;
        }
        .report-title {
            font-size: 16pt;
            font-weight: bold;
            margin-bottom: 8px;
            letter-spacing: 1px;
        }
        .patient-info-header {
            margin-top: 4px;
            text-align: left;
        }
        .info-row {
            display: flex;
            justify-content: space-between;
            margin-bottom: 4px;
            border-bottom: 1px solid #dddddd;
            padding-bottom: 3px;
            gap: 8px;
            font-size: 9.2pt;
            flex-wrap: nowrap;
        }
        .info-row:last-child {
            border-bottom: none;
            margin-bottom: 0;
        }
        .info-item {
            display: flex;
            align-items: baseline;
            gap: 3px;
            white-space: nowrap;
        }
        .info-item.grow {
            flex: 1 1 auto;
            white-space: normal;
        }
        .info-item .label {
            font-weight: bold;
            color: #111111;
            white-space: nowrap;
            flex-shrink: 0;
        }
        .info-item .value {
            border-bottom: 1px solid #888888;
            padding: 0 4px 1px;
            min-width: 28px;
        }
        .postop-banner {
            margin-top: 5px;
            padding: 5px 8px;
            background: #fff8e1;
            border: 1px solid #ffe082;
            border-left: 4px solid #f57c00;
            border-radius: 3px;
            font-size: 9pt;
            text-align: left;
        }
        .pop-change-banner {
            margin-top: 5px;
            padding: 5px 8px;
            background: #fff3e0;
            border: 1px solid #ffcc80;
            border-left: 4px solid #ef6c00;
            border-radius: 3px;
            font-size: 8.8pt;
            text-align: left;
            color: #4e342e;
        }

        /* 统一章节标题 */
        .section-header {
            font-size: 11.5pt;
            font-weight: bold;
            margin: 11px 0 6px;
            padding-bottom: 3px;
            border-bottom: 2px solid #1976d2;
            color: #111111;
            break-after: avoid;
            page-break-after: avoid;
        }
        .subsection-title {
            font-size: 10pt;
            font-weight: bold;
            margin: 7px 0 4px;
            color: #1a237e;
            break-after: avoid;
            page-break-after: avoid;
        }

        /* 医疗单风格数据表 */
        .parameters-table {
            width: 100%;
            border-collapse: collapse;
            margin: 4px 0 9px;
            border: 1.6px solid #000000;
            font-size: 8.8pt;
        }
        .parameters-table thead {
            display: table-header-group;
        }
        .parameters-table tr {
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .parameters-table th,
        .parameters-table td {
            border: 1px solid #222222;
            padding: 4px 4.5px;
            text-align: center;
            vertical-align: middle;
        }
        .parameters-table th {
            background-color: #f3f5f8;
            font-weight: bold;
            color: #111111;
        }
        .parameter-name {
            background-color: #f9fafb;
            font-weight: bold;
        }
        .td-left {
            text-align: left !important;
            padding-left: 6px !important;
        }
        .source-cell {
            font-size: 8pt;
            color: #555555;
        }
        .status-normal {
            color: #1e7e34;
            font-weight: bold;
        }
        .status-warning {
            color: #c87f0a;
            font-weight: bold;
        }
        .abnormal-value {
            color: #d93025;
            font-weight: bold;
        }
        .status-missing {
            color: #666666;
            font-style: italic;
        }
        .exec-done {
            color: #263238;
            font-weight: bold;
        }
        .exec-partial {
            color: #455a64;
            font-weight: bold;
        }
        .normal-value {
            color: #222222;
        }
        .metric-def-table {
            width: 100%;
            border-collapse: collapse;
            margin: 4px 0 9px;
            border: 1.4px solid #222222;
            font-size: 8.1pt;
            line-height: 1.38;
        }
        .metric-def-table thead {
            display: table-header-group;
        }
        .metric-def-table tr {
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .metric-def-table th,
        .metric-def-table td {
            border: 1px solid #444444;
            padding: 3.5px 5px;
            vertical-align: top;
            text-align: left;
        }
        .metric-def-table th {
            background-color: #f3f5f8;
            font-weight: bold;
            text-align: center;
        }

        /* 视觉图表容器 */
        .body-map-section {
            margin: 6px 0 9px;
            text-align: center;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .body-map-section svg {
            width: 100%;
            max-width: 184mm;
            height: auto;
        }
        .visual-block {
            margin: 5px 0 9px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .chart-container {
            margin: 5px 0 8px;
            text-align: center;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .chart-title {
            font-size: 9.5pt;
            font-weight: bold;
            margin-bottom: 3px;
            color: #222222;
        }
        .chart-image {
            max-width: 100%;
            height: auto;
            border: 1px solid #cfd8dc;
            border-radius: 4px;
        }

        /* 客观文字特征卡片 */
        .feature-box {
            margin: 5px 0 9px;
            padding: 7px 11px;
            background: #f8f9fa;
            border: 1px solid #cfd8dc;
            border-left: 4px solid #1976d2;
            border-radius: 3px;
            font-size: 9pt;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .feature-box-title {
            font-weight: bold;
            color: #1565c0;
            margin-bottom: 3px;
            font-size: 9.5pt;
        }
        .feature-list {
            list-style: none;
            padding-left: 0;
        }
        .feature-list li {
            margin: 2px 0;
            line-height: 1.44;
        }

        /* 综合评估结论区域 */
        .evaluation-section {
            margin: 8px 0;
            padding: 8px 11px;
            background: #f8f9fa;
            border: 1px solid #dce1e6;
            border-radius: 4px;
        }
        .evaluation-title {
            font-size: 10.5pt;
            font-weight: bold;
            margin-bottom: 4px;
            color: #111111;
            break-after: avoid;
            page-break-after: avoid;
        }
        .evaluation-item {
            margin-bottom: 2.5px;
            line-height: 1.42;
            font-size: 9pt;
        }
        .abnormal-box {
            margin-top: 6px;
            padding: 6px 9px;
            background: #fff5f5;
            border: 1px solid #f5c6cb;
            border-radius: 4px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .abnormal-box-title {
            font-weight: bold;
            color: #b71c1c;
            font-size: 9.2pt;
            margin-bottom: 2px;
        }
        .abnormal-box ul {
            margin-left: 16px;
            font-size: 8.8pt;
            color: #333333;
        }
        .abnormal-box li {
            margin: 2px 0;
        }

        /* 模块 8：复评对比趋势 */
        .history-section {
            margin: 8px 0;
        }

        /* 模块 9：下肢功能训练建议（仅供参考，须由医师确认） */
        .recommendations-section {
            margin: 9px 0;
        }
        .recommendations-title {
            font-size: 11.5pt;
            font-weight: bold;
            text-align: center;
            margin-bottom: 7px;
            color: #222222;
            border-top: 1.8px solid #333333;
            border-bottom: 1.8px solid #333333;
            padding: 4px 0;
            break-after: avoid;
            page-break-after: avoid;
        }
        .recommendation-item {
            margin-bottom: 5px;
            padding: 5.5px 9px;
            border-left: 4px solid #2196F3;
            background: #f8f9fa;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .recommendation-category {
            font-weight: bold;
            color: #222222;
            margin-bottom: 2px;
            font-size: 9.4pt;
        }
        .recommendation-trigger {
            font-size: 8.2pt;
            color: #607d8b;
            margin-bottom: 2px;
        }
        .recommendation-content {
            color: #333333;
            line-height: 1.46;
            font-size: 9pt;
        }

        /* 模块 10：说明、科研免责、完整 64 位校验码与签名栏 */
        .report-footer-block {
            margin-top: 8px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .disclaimer-banner {
            padding: 5px 9px;
            background: #f5f7fa;
            border: 1px solid #b0bec5;
            border-radius: 3px;
            font-size: 8.8pt;
            font-weight: bold;
            color: #263238;
            text-align: center;
            margin-bottom: 6px;
        }
        .footnote {
            margin-top: 4px;
            font-size: 8.1pt;
            color: #444444;
            line-height: 1.44;
        }
        .hash-code {
            font-family: 'Consolas', 'Courier New', monospace;
            font-size: 7.8pt;
            color: #222222;
            word-break: break-all;
        }
        .signature-section {
            margin-top: 12px;
            display: flex;
            justify-content: space-around;
            break-inside: avoid;
        }
        .signature-item {
            text-align: center;
            font-size: 9.5pt;
        }
        .signature-line {
            width: 112px;
            height: 1px;
            border-bottom: 1px solid #333333;
            margin: 15px auto 4px;
        }
    </style>
</head>
<body>
    <div class="medical-report">
        <!-- 模块 1：报告抬头 & 模块 2：基本信息 -->
        <div class="report-header">
            <div class="report-number">报告编号：{{ report_no }} ｜ 协议版本：V2.0</div>
            <div class="platform-name">双下肢功能动作评估系统</div>
            <h1 class="report-title">双下肢功能动作评估报告</h1>

            <div class="patient-info-header">
                <div class="info-row">
                    <div class="info-item"><span class="label">姓名：</span><span class="value">{{ patient.name }}</span></div>
                    <div class="info-item"><span class="label">性别：</span><span class="value">{{ patient.gender }}</span></div>
                    <div class="info-item"><span class="label">年龄：</span><span class="value">{{ patient.age }} 岁</span></div>
                    <div class="info-item"><span class="label">体重：</span><span class="value">{{ weight_desc }}</span></div>
                    <div class="info-item"><span class="label">评估日期：</span><span class="value">{{ eval_date }}</span></div>
                </div>
                <div class="info-row">
                    <div class="info-item"><span class="label">评估分型：</span><span class="value">{{ population_label }}</span></div>
                    <div class="info-item"><span class="label">评估次序：</span><span class="value">第 {{ visit_number }} 次</span></div>
                    <div class="info-item"><span class="label">科室：</span><span class="value">{{ department }}</span></div>
                    <div class="info-item"><span class="label">操作人员：</span><span class="value">{{ operator_name }}</span></div>
                </div>
                <div class="info-row">
                    <div class="info-item"><span class="label">静立标定：</span><span class="value {{ quiet_calibration_css }}">{{ quiet_calibration_status }}（{{ baseline_load_desc }}）</span></div>
                    <div class="info-item grow"><span class="label">对照标准：</span><span class="value">{{ compare_mode_desc }}</span></div>
                    <div class="info-item"><span class="label">综合评分：</span><span class="value {{ total_norm_css }}">{{ total_score_short }}</span></div>
                </div>
            </div>

            {% if is_post_op and post_op_summary %}
            <div class="postop-banner">
                <strong>术后信息：</strong>手术类型：{{ post_op_summary.surgery_type }} ｜ 患侧：{{ post_op_summary.affected_side_label }} ｜ 术后时间：{{ post_op_summary.post_op_days_text }}
                {% if post_op_summary.highlights %}
                <br><strong>患/健侧实测负重摘要：</strong>{{ post_op_summary.highlights | join("；") }}
                {% endif %}
            </div>
            {% endif %}
            {% if population_changed %}
            <div class="pop-change-banner">
                <strong>分型变更提示：</strong>对比基准分型为【{{ base_population_label }}】，本次变更为【{{ population_label }}】。因两分型适用动作与计分分母口径不同，本次复评不直接对比综合总分，请以各维度得分率及单项实测指标对比为主。
            </div>
            {% endif %}
        </div>

        <!-- 模块 3：评估完成情况 -->
        <div class="section-header">一、评估完成情况与试次明细</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:24%;">概览项目</th>
                    <th style="width:26%;">本次结果</th>
                    <th style="width:22%;">协议标准</th>
                    <th style="width:28%;">状态说明</th>
                </tr>
            </thead>
            <tbody>
                <tr>
                    <td class="parameter-name">静立称重（基准标定）</td>
                    <td class="{{ quiet_calibration_css }}">{{ quiet_calibration_status }}（{{ baseline_load_desc }}）</td>
                    <td>必做标定（不计入动作总数）</td>
                    <td class="{{ quiet_calibration_css }}">{{ baseline_mode_note }}</td>
                </tr>
                <tr>
                    <td class="parameter-name">动作完成统计</td>
                    <td>完成动作 {{ action_completion_text }}</td>
                    <td>{{ population_label }}（{{ applicable_action_count }} 项适用动作）</td>
                    <td class="{{ completion_status_css }}">{{ completion_status_summary }}</td>
                </tr>
                <tr>
                    <td class="parameter-name">采集数据质量</td>
                    <td>有效帧 {{ total_frames }} 帧</td>
                    <td>实测采样频率约 {{ "%.1f"|format(actual_sample_rate_hz) }} Hz</td>
                    <td class="normal-value">已完成边缘坏点/误踩与静默段自动清洗</td>
                </tr>
            </tbody>
        </table>

        <div class="subsection-title">1.1 四项功能动作状态与多遍汇总规则</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:14%;">功能动作</th>
                    <th style="width:15%;">执行状态</th>
                    <th style="width:15%;">支撑方式</th>
                    <th style="width:12%;">试次统计</th>
                    <th style="width:32%;">多遍 / 多组汇总取值规则</th>
                    <th style="width:12%;">单项评级</th>
                </tr>
            </thead>
            <tbody>
                {% for ao in action_overview_rows %}
                <tr>
                    <td class="parameter-name">{{ ao.action_name }}</td>
                    <td class="{{ ao.status_css }}">{{ ao.status_label }}</td>
                    <td>{{ ao.support_mode }}</td>
                    <td>{{ ao.trial_count_text }}</td>
                    <td class="td-left">{{ ao.aggregation_rule }}</td>
                    <td class="{{ ao.css }}">{{ ao.tier_label }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>

        <div class="subsection-title">1.2 分项试次明细（每遍 / 每组分别展示）</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:20%;">试次名称</th>
                    <th style="width:11%;">支撑方式</th>
                    <th style="width:13%;">时长 / 帧数</th>
                    <th style="width:34%;">核心实测结果</th>
                    <th style="width:11%;">执行状态</th>
                    <th style="width:11%;">单项评级</th>
                </tr>
            </thead>
            <tbody>
                {% for tr in trial_summary_rows %}
                <tr>
                    <td class="parameter-name">{{ tr.name }}</td>
                    <td>{{ tr.support_mode }}</td>
                    <td>{{ tr.duration_frames }}</td>
                    <td class="td-left">{{ tr.result }}</td>
                    <td class="{{ tr.status_css }}">{{ tr.status_text }}</td>
                    <td class="{{ tr.css }}">{{ tr.tier_label }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>

        <!-- 模块 4：核心结果 -->
        <div class="section-header">二、核心评估结果与双标准参数对照</div>
        {% if gait_lr_rows %}
        <div class="subsection-title">2.1 多动作{{ '患/健侧' if is_post_op else '左右侧' }}实测对比表</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:20%;">测试参数</th>
                    <th style="width:12%;">{{ '患 / 健侧' if is_post_op else '左 / 右侧' }}</th>
                    <th style="width:22%;">实测数值</th>
                    <th style="width:20%;">参考值</th>
                    <th style="width:10%;">单位</th>
                    <th style="width:16%;">评级</th>
                </tr>
            </thead>
            <tbody>
                {% for grp in gait_lr_rows %}
                    {% for side_lbl, val_txt, val_css, eval_txt in grp.sides %}
                    <tr>
                        {% if loop.first %}
                        <td class="parameter-name" rowspan="{{ grp.sides|length }}">{{ grp.param }}</td>
                        {% endif %}
                        <td>{{ side_lbl }}</td>
                        <td class="{{ val_css }}">{{ val_txt }}</td>
                        {% if loop.first %}
                        <td rowspan="{{ grp.sides|length }}">{{ grp.ref }}</td>
                        <td rowspan="{{ grp.sides|length }}">{{ grp.unit }}</td>
                        {% endif %}
                        <td class="{{ val_css }}">{{ eval_txt }}</td>
                    </tr>
                    {% endfor %}
                {% endfor %}
            </tbody>
        </table>
        {% endif %}

        <div class="subsection-title">2.2 下肢功能核心参数对照表</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:10%;">动作</th>
                    <th style="width:16%;">核心参数</th>
                    <th style="width:12%;">说明 / 侧别</th>
                    <th style="width:11%;">本次实测</th>
                    <th style="width:13%;">参考值</th>
                    {% if has_baseline %}
                    <th style="width:10%;">{{ compared_label }}</th>
                    <th style="width:11%;">较基准变化</th>
                    {% else %}
                    <th style="width:9%;">评级</th>
                    {% endif %}
                    <th style="width:12%;">参考来源</th>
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
                    <td class="source-cell">{{ row.source_note }}</td>
                    <td>{{ row.unit }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>

        <div class="subsection-title">2.3 平衡功能与 COP 辅助参考（COP 不作异常判定）</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:26%;">平衡与参考项目</th>
                    <th style="width:28%;">本次实测数值</th>
                    <th style="width:16%;">参考值</th>
                    <th style="width:8%;">单位</th>
                    <th style="width:22%;">评级 / 说明</th>
                </tr>
            </thead>
            <tbody>
                {% for br in balance_rows %}
                <tr>
                    <td class="parameter-name">{{ br.param }}</td>
                    <td class="{{ br.css }}">{{ br.value }}</td>
                    <td>{{ br.ref }}</td>
                    <td>{{ br.unit }}</td>
                    <td class="{{ br.css }}">{{ br.eval }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>
        {% if cop_trajectory_b64 %}
        <div class="chart-container">
            <img class="chart-image" src="data:image/png;base64,{{ cop_trajectory_b64 }}" alt="静立与单腿稳定段COP压力中心轨迹图">
        </div>
        {% endif %}

        <!-- 模块 5：维度评分（唯一七维度 100 分折算体系 + 后视图人形图 + 横向对比图 + 结论） -->
        <div class="section-header">三、七维度综合评分（维度评级）与解剖部位实测映射</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:24%;">综合评分项目</th>
                    <th style="width:32%;">本次结果</th>
                    <th style="width:18%;">参考值</th>
                    <th style="width:26%;">综合评级 / 较基准变化</th>
                </tr>
            </thead>
            <tbody>
                <tr>
                    <td class="parameter-name">七维度综合评分（唯一评分体系）</td>
                    <td class="{{ total_norm_css }}">{{ total_score_display }}</td>
                    <td>≥ 80.0 分（暂定参考值）</td>
                    <td class="{{ total_change_css if has_baseline else total_norm_css }}">{{ total_change_text if has_baseline else total_norm_status }}</td>
                </tr>
            </tbody>
        </table>

        <div class="body-map-section">
            {{ body_svg|safe }}
        </div>

        <div class="chart-container">
            <img class="chart-image" src="data:image/png;base64,{{ dim_chart_b64 }}" alt="七维度功能得分率对比图">
        </div>

        <div class="evaluation-section">
            <div class="evaluation-title">综合评估结论：</div>
            {% for line in conclusions %}
            <div class="evaluation-item">{{ loop.index }}. {{ line }}</div>
            {% endfor %}
            {% if abnormal_findings %}
            <div class="abnormal-box">
                <div class="abnormal-box-title">重点关注偏弱项：</div>
                <ul>
                    {% for item in abnormal_findings %}
                    <li>{{ item }}</li>
                    {% endfor %}
                </ul>
            </div>
            {% endif %}
        </div>

        <!-- 模块 6：足底压力分布 -->
        {% if plantar_heatmap_b64 %}
        <div class="section-header">四、静立足底压力分布与分区特征</div>
        <div class="visual-block">
            <div class="chart-container">
                <img class="chart-image" src="data:image/png;base64,{{ plantar_heatmap_b64 }}" alt="静立足底压力分布热力图">
            </div>
            {% if plantar_features %}
            <div class="feature-box">
                <div class="feature-box-title">足底三区压力分布实测特征（客观描述，不作足部疾病诊断）：</div>
                <ul class="feature-list">
                    {% for feat in plantar_features %}
                    <li><strong>{{ feat.zone }}：</strong>{{ feat.detail }}</li>
                    {% endfor %}
                </ul>
            </div>
            {% endif %}
        </div>
        {% endif %}

        <!-- 模块 7：动作波形（每个已完成动作独立一张完整时间轴高清波形图） -->
        {% if action_waveform_charts %}
        <div class="section-header">五、分动作完整动力学过程波形</div>
        {% for wf in action_waveform_charts %}
        <div class="chart-container">
            <img class="chart-image" src="data:image/png;base64,{{ wf.image_b64 }}" alt="{{ wf.title }}">
        </div>
        {% endfor %}
        {% endif %}

        <!-- 模块 8：复评对比（第 2 次评估起显示） -->
        {% if trend_charts %}
        <div class="section-header">六、历次复评对比与双参考线趋势</div>
        {% if population_changed %}
        <div class="pop-change-banner" style="margin-bottom:6px;">
            <strong>跨分型复评说明：</strong>历史记录中存在分型变更（{{ base_population_label }} → {{ population_label }}），以下趋势图仅展示可跨分型对比的单项实测指标，不绘制综合总分折线。
        </div>
        {% endif %}
        <div class="history-section">
            {% for chart in trend_charts %}
            <div class="chart-container">
                <div class="chart-title">{{ chart.title }}</div>
                <img class="chart-image" src="data:image/png;base64,{{ chart.image_b64 }}" alt="{{ chart.title }}">
            </div>
            {% endfor %}
        </div>
        {% endif %}

        <!-- 模块 9：下肢功能训练建议（仅供参考，须由医师确认） -->
        <div class="recommendations-section">
            <div class="recommendations-title">下肢功能训练建议（仅供参考，须由医师确认）</div>
            {% for rec in recommendations %}
            <div class="recommendation-item">
                <div class="recommendation-category">■ {{ loop.index }}. {{ rec.category }}</div>
                {% if rec.trigger_condition %}
                <div class="recommendation-trigger">触发依据：{{ rec.trigger_condition }}</div>
                {% endif %}
                <div class="recommendation-content">{{ rec.content }}</div>
            </div>
            {% endfor %}
        </div>

        <!-- 附录：指标算法定义与检测循环说明（用户复核补充项） -->
        {% if metric_definitions %}
        <div class="section-header">七、指标算法定义与检测循环说明</div>
        <table class="metric-def-table">
            <thead>
                <tr>
                    <th style="width:17%;">动作 / 评分模块</th>
                    <th style="width:42%;">检测循环（起点 → 顶点 / 稳态 → 终点与阈值）</th>
                    <th style="width:41%;">核心指标算法定义与计算公式</th>
                </tr>
            </thead>
            <tbody>
                {% for md in metric_definitions %}
                <tr>
                    <td class="parameter-name">{{ md.action }}</td>
                    <td>{{ md.cycle }}</td>
                    <td>{{ md.formula }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>
        {% endif %}

        <!-- 模块 10：说明与免责、参考值来源、硬件实测规格、完整 64 位 SHA-256 校验码与签名栏 -->
        <div class="report-footer-block">
            <div class="disclaimer-banner">本报告仅供科研使用，不作为临床诊断依据。</div>
            <div class="footnote">
                <p><strong>【测量设备、参考值来源与数据完整性说明】</strong>
                1. 采集硬件：柔性纤维足底压力传感垫（有效感应面积 1650×900mm，32×32 共 1024 个传感点，本次实测采样频率约 {{ "%.1f"|format(actual_sample_rate_hz) }}Hz）；信号经空垫调零、边缘坏点/误踩过滤、静默裁切与平稳段提取后生成；压力读数在完成标准砝码力值标定前仅用于相对占比分析（手扶比例均标“未标定”）。
                2. 参考值出处：五次坐站 12.0s 界值引用 AWGS 2019，单腿站立 5.0s 警戒线引用 Vellas 1997（单次计时上限随分型设定为 {{ sls_cap_sec }}s）；原地踏步步频与支撑/摆动相占比为“借用行走参考值，待临床标定”（默认仅作参考展示）；其余指标及综合评分参考值均属“暂定参考值，待临床确认”，临床团队可在系统设置中按需调整。
                3. 评级口径与辅助指标：表 1.1/1.2/2.1/2.2 与人形图卡片均采用单项参考值评级，第三章柱状图与维度结论采用七维度得分率“维度评级”；COP 摆动路径与面积仅作辅助参考，不作异常判定；试验性跌倒风险评分默认隐藏（如需科研查看可在设置中开启，且不作等级与临床判定）。
                {% if sls_cop_note %}{{ sls_cop_note }}{% endif %}</p>
                <p><strong>数据防篡改校验码（完整 64 位 SHA-256）：</strong><span class="hash-code">{{ integrity_code }}</span></p>
            </div>

            <div class="signature-section">
                <div class="signature-item">
                    <div class="signature-line"></div>
                    <p>操作人员</p>
                </div>
                <div class="signature-item">
                    <div class="signature-line"></div>
                    <p>审核医师</p>
                </div>
                <div class="signature-item">
                    <div class="signature-line"></div>
                    <p>主治医师</p>
                </div>
            </div>
        </div>
    </div>
</body>
</html>
""")


def render_report_html(report_data: Dict[str, Any]) -> str:
    """将 V2.0 十模块合规报告数据模型渲染为完整离线 HTML 字符串。"""
    patient = report_data["patient"]
    session = report_data["session"]
    am = report_data["action_metrics"]
    quiet = am.get("quiet_stand") or {}
    sls = am.get("single_leg") or {}
    visuals = report_data.get("visuals") or {}

    evaluation_complete = bool(report_data.get("evaluation_complete", report_data.get("total_score") is not None))
    is_normalized_score = bool(report_data.get("is_normalized_score", False))
    applicable_max_score = float(report_data.get("applicable_max_score", 100.0))
    population_changed = bool(report_data.get("population_changed", False))
    total_score = report_data.get("total_score")

    body_svg = render_human_body_svg(
        report_data["body_parts"],
        total_score,
        report_data.get("total_change_text", ""),
        evaluation_complete=evaluation_complete,
        is_normalized_score=is_normalized_score,
        applicable_max_score=applicable_max_score,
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
            "total_score": total_score,
            "action_metrics": am,
        },
        compared_session=report_data["compared_session"],
        compared_label=report_data["compared_label"],
        population_changed=population_changed,
    )

    baseline_assisted = bool(quiet.get("assisted", session.get("baseline_assisted", False)))
    if quiet.get("baseline_total_load"):
        bl_desc = f"{float(quiet['baseline_total_load']):.0f}" + ("·双手轻扶" if baseline_assisted else "·独立站立")
    else:
        bl_desc = "未标定"

    if quiet.get("performed"):
        baseline_mode_note = "已标注双手轻扶（本次不计算手扶分担比例）" if baseline_assisted else "独立站立标定，已作为支撑依赖计算基准"
    else:
        baseline_mode_note = "未完成有效静立标定"

    sls_cop_note = ""
    if sls.get("performed"):
        parts = []
        if sls.get("cop_left_path_mm") is not None and sls.get("cop_left_area_mm2") is not None:
            parts.append(f"左单腿稳定段 COP 路径 {sls['cop_left_path_mm']}mm / 面积 {sls['cop_left_area_mm2']}mm²")
        if sls.get("cop_right_path_mm") is not None and sls.get("cop_right_area_mm2") is not None:
            parts.append(f"右单腿稳定段 COP 路径 {sls['cop_right_path_mm']}mm / 面积 {sls['cop_right_area_mm2']}mm²")
        if parts:
            sls_cop_note = "单腿稳定段 COP 辅助参考：" + "；".join(parts) + "。"

    compare_mode = (
        f"参考值 + {report_data['compared_label']}"
        if report_data["has_baseline"]
        else "参考值（首次建档）"
    )
    eval_date = str(session.get("created_time") or datetime.now().isoformat())[:16].replace("T", " ")
    report_no = session.get("session_code") or f"LL-{uuid.uuid4().hex[:8]}"
    integrity_code = compute_report_integrity_code(report_data)

    weight_val = patient.get("weight_kg")
    weight_desc = f"{float(weight_val):.1f} kg" if weight_val not in (None, "", 0, 0.0) else "未填"
    department = str(session.get("department") or "康复医学科").strip() or "康复医学科"
    operator_name = str(session.get("operator_name") or "未填写").strip() or "未填写"

    if evaluation_complete and total_score is not None:
        total_score_short = f"{total_score:.1f} 分（{report_data.get('total_norm_status', '')}）"
    else:
        total_score_short = "评估不完整"

    # E3：优先使用分动作独立波形列表；若调用方仅传入旧键则兼容包装
    waveform_charts = list(visuals.get("action_waveform_charts") or [])
    if not waveform_charts and visuals.get("action_waveforms_b64"):
        waveform_charts = [{
            "action_code": "COMBINED",
            "title": "动作动力学过程波形",
            "image_b64": visuals["action_waveforms_b64"],
        }]

    return REPORT_HTML_TEMPLATE.render(
        report_no=report_no,
        integrity_code=integrity_code,
        patient=patient,
        weight_desc=weight_desc,
        department=department,
        operator_name=operator_name,
        eval_date=eval_date,
        visit_number=session.get("visit_number", 1),
        population_label=report_data.get("population_label", "活力型"),
        population_changed=population_changed,
        base_population_label=report_data.get("base_population_label", ""),
        is_post_op=bool(report_data.get("is_post_op", False)),
        post_op_summary=report_data.get("post_op_summary"),
        compare_mode_desc=compare_mode,
        baseline_load_desc=bl_desc,
        baseline_mode_note=baseline_mode_note,
        quiet_calibration_status=report_data.get("quiet_calibration_status", "标定异常"),
        quiet_calibration_css=report_data.get("quiet_calibration_css", "abnormal-value"),
        evaluation_complete=evaluation_complete,
        total_score=total_score,
        total_score_display=report_data.get("total_score_display", "评估不完整，未出具综合评分"),
        total_score_short=total_score_short,
        total_norm_status=report_data.get("total_norm_status", "评估不完整"),
        total_norm_css=report_data.get("total_norm_css", "status-missing"),
        total_change_text=report_data.get("total_change_text", ""),
        total_change_css=report_data.get("total_change_css", "normal-value"),
        action_completion_text=report_data.get("action_completion_text", "0/4 项"),
        applicable_action_count=report_data.get("applicable_action_count", 4),
        completion_status_summary=report_data.get(
            "completion_status_summary",
            "全部适用动作已完成有效采集" if evaluation_complete else "存在未评估或采集无效项，未出具综合评分",
        ),
        completion_status_css=report_data.get(
            "completion_status_css",
            "exec-done" if evaluation_complete else "status-warning",
        ),
        total_frames=report_data.get("total_frames", 0),
        actual_sample_rate_hz=float(report_data.get("actual_sample_rate_hz", 45.0)),
        sls_cap_sec=int(report_data.get("sls_cap_sec", 15)),
        body_svg=body_svg,
        action_overview_rows=report_data.get("action_overview_rows") or [],
        trial_summary_rows=report_data.get("trial_summary_rows") or [],
        plantar_heatmap_b64=visuals.get("plantar_heatmap_b64"),
        plantar_features=visuals.get("plantar_features") or [],
        gait_lr_rows=report_data.get("gait_lr_rows") or [],
        table_rows=report_data["table_rows"],
        balance_rows=report_data.get("balance_rows") or [],
        cop_trajectory_b64=visuals.get("cop_trajectory_b64"),
        action_waveform_charts=waveform_charts,
        has_baseline=report_data["has_baseline"],
        compared_label=report_data["compared_label"],
        dim_chart_b64=dim_chart_b64,
        conclusions=report_data["conclusions"],
        abnormal_findings=report_data.get("abnormal_findings") or [],
        trend_charts=trend_charts,
        recommendations=report_data["recommendations"],
        metric_definitions=report_data.get("metric_definitions") or [],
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


def _build_chromium_print_cmd(
    browser_exe: str,
    user_data_dir: str,
    pdf_path: Path,
    uri: str,
    headless_flag: str = "--headless=new",
) -> list[str]:
    """构造最小权限无头打印命令行（严禁跨文件访问，彻底禁用 JavaScript）。"""
    return [
        browser_exe,
        headless_flag,
        "--disable-gpu",
        "--disable-javascript",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--no-pdf-header-footer",
        f"--user-data-dir={user_data_dir}",
        f"--print-to-pdf={str(pdf_path.resolve())}",
        uri,
    ]


def _run_cancellable_process(
    cmd: list[str],
    timeout_sec: float = 45.0,
    cancel: Optional[threading.Event] = None,
    creationflags: int = 0,
) -> int:
    """运行无头子进程，支持取消事件即时终止与超时强制回收，避免残留孤儿浏览器进程。"""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    deadline = time.monotonic() + float(timeout_sec)
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                return int(rc)
            if cancel is not None and cancel.is_set():
                proc.kill()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                raise InterruptedError("已取消生成报告")
            if time.monotonic() >= deadline:
                proc.kill()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                return -1
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass


def _convert_html_to_pdf_chromium(
    html_path: Path,
    pdf_path: Path,
    browser_exe: str,
    cancel: Optional[threading.Event] = None,
    timeout_sec: float = 45.0,
) -> bool:
    """通过无头 Chromium 将本地 HTML 直接打印为矢量 A4 PDF（使用独立临时 Profile，不干扰用户浏览器）。"""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    uri = html_path.resolve().as_uri()
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    with tempfile.TemporaryDirectory(prefix="ll_pdf_profile_") as user_data_dir:
        cmd = _build_chromium_print_cmd(browser_exe, user_data_dir, pdf_path, uri, "--headless=new")
        rc = _run_cancellable_process(cmd, timeout_sec=timeout_sec, cancel=cancel, creationflags=creationflags)
        if rc == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1024:
            return True
        cmd2 = _build_chromium_print_cmd(browser_exe, user_data_dir, pdf_path, uri, "--headless")
        rc2 = _run_cancellable_process(cmd2, timeout_sec=timeout_sec, cancel=cancel, creationflags=creationflags)
        return rc2 == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1024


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
    doc = SimpleDocTemplate(str(pdf_path), pagesize=A4, leftMargin=32, rightMargin=32, topMargin=32, bottomMargin=32)
    title_style = ParagraphStyle("title", fontName=font_name, fontSize=15, leading=20, alignment=1)
    h2_style = ParagraphStyle("h2", fontName=font_name, fontSize=11.5, leading=16, spaceBefore=9, spaceAfter=5)
    body_style = ParagraphStyle("body", fontName=font_name, fontSize=9, leading=13.5)

    patient = report_data["patient"]
    score_txt = report_data.get("total_score_display") or (
        f"{report_data['total_score']:.1f}/100 分" if report_data.get("total_score") is not None else "评估不完整，未出具综合评分"
    )
    integrity_code = compute_report_integrity_code(report_data)

    story = [
        Paragraph("双下肢功能动作评估系统", title_style),
        Paragraph("双下肢功能动作评估报告（协议版本 V2.0）", title_style),
        Spacer(1, 6),
        Paragraph(
            f"姓名：{patient['name']} ｜ 性别：{patient['gender']} ｜ 年龄：{patient['age']}岁 ｜ "
            f"评估分型：{report_data.get('population_label', '活力型')} ｜ "
            f"综合评分：{score_txt} ｜ 对照标准：{report_data['compared_label']}",
            body_style,
        ),
        Spacer(1, 8),
        Paragraph("一、核心参数对照表", h2_style),
    ]

    if report_data["has_baseline"]:
        data = [["动作", "参数", "本次", "参考值", "对比基准", "变化", "来源", "单位"]]
        for r in report_data["table_rows"]:
            data.append([
                r["action_name"], r["param_name"], r["current_display"], r["normal_display"],
                r["baseline_display"], r["change_text"], r.get("source_note", ""), r["unit"],
            ])
    else:
        data = [["动作", "参数", "本次", "参考值", "评级", "来源", "单位"]]
        for r in report_data["table_rows"]:
            data.append([
                r["action_name"], r["param_name"], r["current_display"], r["normal_display"],
                r["normal_status"], r.get("source_note", ""), r["unit"],
            ])

    tbl = Table(data, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font_name),
        ("FONTSIZE", (0, 0), (-1, -1), 7.8),
        ("GRID", (0, 0), (-1, -1), 0.6, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
    ]))
    story.append(tbl)
    story.append(Paragraph("二、综合评估结论", h2_style))
    for idx, line in enumerate(report_data["conclusions"], 1):
        story.append(Paragraph(f"{idx}. {line}", body_style))
    story.append(Paragraph("三、下肢功能训练建议（仅供参考，须由医师确认）", h2_style))
    for idx, rec in enumerate(report_data["recommendations"], 1):
        story.append(Paragraph(f"{idx}. {rec['category']}：{rec['content']}", body_style))
    if report_data.get("metric_definitions"):
        story.append(Paragraph("四、指标算法定义与检测循环说明", h2_style))
        for md in report_data["metric_definitions"]:
            story.append(Paragraph(f"• {md['action']}：{md['cycle']} {md['formula']}", body_style))
    story.append(Spacer(1, 8))
    story.append(Paragraph("本报告仅供科研使用，不作为临床诊断依据。", body_style))
    story.append(Paragraph(f"数据防篡改校验码（SHA-256）：{integrity_code}", body_style))

    doc.build(story)
    return pdf_path.is_file() and pdf_path.stat().st_size > 512


def export_session_pdf_report(
    report_data: Dict[str, Any],
    output_dir: Optional[str | Path] = None,
    keep_html: bool = False,
    cancel: Optional[threading.Event] = None,
) -> Tuple[str, Optional[str]]:
    """
    渲染并导出正式 A4 PDF 报告（严格仅输出 PDF，中间 HTML 仅在系统临时目录渲染并自动销毁）。
    当 output_dir 为空时，自动读取用户配置的报告存储目录（config.ini [PATHS] reports_dir）。
    返回：(pdf_path_str, None)。
    """
    now = datetime.now()
    base_dir = Path(output_dir).expanduser().resolve() if output_dir else get_reports_storage_dir()
    base_dir.mkdir(parents=True, exist_ok=True)

    raw_name = str(report_data["patient"].get("name") or "受试者")
    safe_name = sanitize_filename(raw_name, default="受试者", max_len=48)
    visit = report_data["session"].get("visit_number", 1)
    stem = f"{safe_name}-双下肢功能动作评估报告-第{visit}次-{now:%Y%m%d_%H%M%S}-{uuid.uuid4().hex[:6]}"
    pdf_path = base_dir / f"{stem}.pdf"

    if cancel is not None and cancel.is_set():
        raise InterruptedError("已取消生成报告")

    html_content = render_report_html(report_data)

    def _render_from_html_file(target_html: Path) -> bool:
        target_html.write_text(html_content, encoding="utf-8")
        browser_exe = _find_chromium_executable()
        if browser_exe:
            try:
                if _convert_html_to_pdf_chromium(target_html, pdf_path, browser_exe, cancel=cancel):
                    return True
            except InterruptedError:
                pdf_path.unlink(missing_ok=True)
                raise
            except Exception:
                pass
        if cancel is not None and cancel.is_set():
            pdf_path.unlink(missing_ok=True)
            raise InterruptedError("已取消生成报告")
        return _fallback_reportlab_pdf(report_data, pdf_path)

    with tempfile.TemporaryDirectory(prefix="ll_assess_pdf_") as html_tmp_dir:
        temp_html = Path(html_tmp_dir) / f"{stem}.html"
        pdf_ok = _render_from_html_file(temp_html)

    if not pdf_ok:
        raise RuntimeError("PDF 报告导出失败：未能通过 Edge/Chrome 或 ReportLab 生成有效 PDF")

    return str(pdf_path.resolve()), None
