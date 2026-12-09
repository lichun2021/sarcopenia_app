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
import threading
import time
from typing import Any, Dict, Optional, Tuple
import uuid

from jinja2 import Environment, StrictUndefined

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
    <title>肌少症智能分析报告（综合）</title>
    <style>
        @page {
            size: A4 portrait;
            margin: 10mm 12mm;
        }
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        body {
            font-family: 'SimSun', '宋体', 'Microsoft YaHei', serif;
            font-size: 10pt;
            line-height: 1.45;
            color: #000000;
            background: #ffffff;
        }
        .medical-report {
            max-width: 210mm;
            margin: 0 auto;
            background: #ffffff;
            padding: 2mm 2mm;
        }

        /* 报告头部（完整保留原 V1 医院标准两行就诊栏 + V2 双标准增强栏） */
        .report-header {
            text-align: center;
            margin-bottom: 12px;
            border-bottom: 2px solid #000000;
            padding-bottom: 10px;
        }
        .report-number {
            text-align: right;
            font-size: 9pt;
            color: #333333;
            margin-bottom: 4px;
        }
        .hospital-name {
            font-size: 17pt;
            font-weight: bold;
            margin-bottom: 2px;
            letter-spacing: 1px;
        }
        .report-title {
            font-size: 14.5pt;
            font-weight: bold;
            margin-bottom: 10px;
        }
        .patient-info-header {
            margin-top: 6px;
            text-align: left;
        }
        .info-row {
            display: flex;
            justify-content: space-between;
            margin-bottom: 4px;
            border-bottom: 1px solid #dddddd;
            padding-bottom: 3px;
            gap: 10px;
            font-size: 9.5pt;
        }
        .info-row:last-child {
            border-bottom: none;
            margin-bottom: 0;
        }
        .info-item {
            display: flex;
            align-items: baseline;
            gap: 4px;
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
            padding: 0 5px 1px;
            min-width: 36px;
            white-space: nowrap;
        }

        /* 统一章节标题（保留原 V1 蓝线与层级感） */
        .section-header {
            font-size: 12pt;
            font-weight: bold;
            margin: 12px 0 6px;
            padding-bottom: 3px;
            border-bottom: 2px solid #1976d2;
            color: #111111;
            break-after: avoid;
            page-break-after: avoid;
        }
        .subsection-title {
            font-size: 10.5pt;
            font-weight: bold;
            margin: 8px 0 4px;
            color: #1a237e;
            break-after: avoid;
            page-break-after: avoid;
        }

        /* 标准医院表格（保留原 V1 .parameters-table / .analysis-table 黑框样式） */
        .parameters-table {
            width: 100%;
            border-collapse: collapse;
            margin: 5px 0 10px;
            border: 1.8px solid #000000;
            font-size: 9.2pt;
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
            padding: 4.5px 5px;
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
            padding-left: 7px !important;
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
            color: #777777;
            font-style: italic;
        }
        .normal-value {
            color: #222222;
        }

        /* 医学人形图容器 */
        .body-map-section {
            margin: 8px 0 10px;
            text-align: center;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .body-map-section svg {
            width: 100%;
            max-width: 184mm;
            height: auto;
        }

        /* 视觉图表容器（热力图 / COP轨迹 / 波形图 / 趋势图） */
        .visual-block {
            margin: 6px 0 10px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .chart-container {
            margin: 6px 0 8px;
            text-align: center;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .chart-title {
            font-size: 10pt;
            font-weight: bold;
            margin-bottom: 4px;
            color: #222222;
        }
        .chart-image {
            max-width: 100%;
            height: auto;
            border: 1px solid #cfd8dc;
            border-radius: 4px;
        }

        /* 原 V1 足底压力分布特征卡片 */
        .feature-box {
            margin: 6px 0 10px;
            padding: 8px 12px;
            background: #f8f9fa;
            border: 1px solid #cfd8dc;
            border-left: 4px solid #1976d2;
            border-radius: 3px;
            font-size: 9.2pt;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .feature-box-title {
            font-weight: bold;
            color: #1565c0;
            margin-bottom: 4px;
            font-size: 9.8pt;
        }
        .feature-list {
            list-style: none;
            padding-left: 0;
        }
        .feature-list li {
            margin: 2.5px 0;
            line-height: 1.45;
        }

        /* 评估结论区域（原 V1 浅灰卡片 + 异常发现要点清单；允许自然接续图表下方避免留大白页） */
        .evaluation-section {
            margin: 10px 0;
            padding: 9px 12px;
            background: #f8f9fa;
            border: 1px solid #dce1e6;
            border-radius: 5px;
        }
        .evaluation-title {
            font-size: 11pt;
            font-weight: bold;
            margin-bottom: 5px;
            color: #111111;
            break-after: avoid;
            page-break-after: avoid;
        }
        .evaluation-item {
            margin-bottom: 3px;
            line-height: 1.44;
            font-size: 9.3pt;
        }
        .abnormal-box {
            margin-top: 6px;
            padding: 6px 10px;
            background: #fff5f5;
            border: 1px solid #f5c6cb;
            border-radius: 4px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .abnormal-box-title {
            font-weight: bold;
            color: #b71c1c;
            font-size: 9.5pt;
            margin-bottom: 3px;
        }
        .abnormal-box ul {
            margin-left: 16px;
            font-size: 9pt;
            color: #333333;
        }
        .abnormal-box li {
            margin: 2px 0;
        }

        /* 原 V1 蓝框「专业医学建议」 */
        .medical-advice-box {
            margin: 10px 0;
            padding: 9px 12px;
            background: #f0f8ff;
            border: 1px solid #4682b4;
            border-radius: 4px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .medical-advice-box h4 {
            color: #1565c0;
            font-size: 10.5pt;
            margin-bottom: 5px;
        }
        .medical-advice-list {
            list-style: none;
            padding-left: 0;
            font-size: 9.3pt;
        }
        .medical-advice-list li {
            margin: 3.5px 0;
            padding-left: 14px;
            position: relative;
            line-height: 1.48;
        }
        .medical-advice-list li:before {
            content: "•";
            position: absolute;
            left: 2px;
            color: #1565c0;
            font-weight: bold;
        }

        /* 康复训练建议区域（原 V1 双黑线标题 + ■ 蓝左竖线卡片） */
        .recommendations-section {
            margin: 10px 0;
        }
        .recommendations-title {
            font-size: 12.5pt;
            font-weight: bold;
            text-align: center;
            margin-bottom: 8px;
            color: #222222;
            border-top: 2px solid #333333;
            border-bottom: 2px solid #333333;
            padding: 4px 0;
            break-after: avoid;
            page-break-after: avoid;
        }
        .recommendation-item {
            margin-bottom: 6px;
            padding: 6px 10px;
            border-left: 4px solid #2196F3;
            background: #f8f9fa;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .recommendation-category {
            font-weight: bold;
            color: #222222;
            margin-bottom: 2px;
            font-size: 9.8pt;
        }
        .recommendation-content {
            color: #444444;
            line-height: 1.48;
            font-size: 9.2pt;
        }

        /* 评估历史趋势区块 */
        .history-section {
            margin: 10px 0;
        }
        .history-title {
            font-size: 12pt;
            font-weight: bold;
            text-align: center;
            margin-bottom: 8px;
            color: #222222;
            border-top: 1.8px solid #333333;
            border-bottom: 1.8px solid #333333;
            padding: 4px 0;
            break-after: avoid;
            page-break-after: avoid;
        }

        /* 尾部脚注与三栏医师签名紧贴主体不落单 */
        .report-footer-block {
            margin-top: 8px;
            break-inside: avoid;
            page-break-inside: avoid;
        }
        .footnote {
            margin-top: 6px;
            font-size: 8.3pt;
            color: #555555;
            line-height: 1.4;
        }
        .signature-section {
            margin-top: 14px;
            display: flex;
            justify-content: space-around;
            break-inside: avoid;
        }
        .signature-item {
            text-align: center;
            font-size: 10pt;
        }
        .signature-line {
            width: 115px;
            height: 1px;
            border-bottom: 1px solid #333333;
            margin: 16px auto 4px;
        }
    </style>
</head>
<body>
    <div class="medical-report">
        <!-- 报告头部（保留原 V1 医院标准全部字段 + 融合 V2 双标准信息） -->
        <div class="report-header">
            <div class="report-number">报告编号：{{ report_no }} ｜ 协议版本：V2.0</div>
            <h1 class="hospital-name">肌智神护 AI 平台</h1>
            <h2 class="report-title">肌少症智能分析报告（综合）</h2>

            <div class="patient-info-header">
                <div class="info-row">
                    <div class="info-item"><span class="label">姓名：</span><span class="value">{{ patient.name }}</span></div>
                    <div class="info-item"><span class="label">性别：</span><span class="value">{{ patient.gender }}</span></div>
                    <div class="info-item"><span class="label">年龄：</span><span class="value">{{ patient.age }} 岁</span></div>
                    <div class="info-item"><span class="label">评估日期：</span><span class="value">{{ eval_date }}</span></div>
                </div>
                <div class="info-row">
                    <div class="info-item"><span class="label">就诊号：</span><span class="value">{{ visit_code }}</span></div>
                    <div class="info-item"><span class="label">科室：</span><span class="value">康复医学科</span></div>
                    <div class="info-item"><span class="label">测试类型：</span><span class="value">综合评估（{{ completed_trial_count }}/{{ total_trial_count }} 项）</span></div>
                    <div class="info-item"><span class="label">有效数据帧：</span><span class="value">{{ total_frames }} 帧</span></div>
                </div>
                <div class="info-row">
                    <div class="info-item"><span class="label">评估次序：</span><span class="value">第 {{ visit_number }} 次</span></div>
                    <div class="info-item grow"><span class="label">对照标准：</span><span class="value">{{ compare_mode_desc }}</span></div>
                    <div class="info-item"><span class="label">静立基准：</span><span class="value">{{ baseline_load_desc }}</span></div>
                    <div class="info-item"><span class="label">综合评分：</span><span class="value {{ total_norm_css }}">{{ "%.1f"|format(total_score) }} 分（{{ risk_level_cn }}）</span></div>
                </div>
            </div>
        </div>

        <!-- 一、综合评估结果总览 + 解剖部位评分图 + 测试项目汇总表（原 V1 + V2 做加法） -->
        <div class="section-header">一、综合评估总览与下肢功能解剖部位评分</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:22%;">评估项目</th>
                    <th style="width:26%;">本次结果</th>
                    <th style="width:22%;">参考范围</th>
                    <th style="width:30%;">临床状态 / 变化</th>
                </tr>
            </thead>
            <tbody>
                <tr>
                    <td class="parameter-name">综合功能评分</td>
                    <td class="{{ total_norm_css }}">{{ "%.1f"|format(total_score) }} / 100 分</td>
                    <td>[80.0 ~ 100.0]</td>
                    <td class="{{ total_change_css if has_baseline else total_norm_css }}">{{ total_change_text if has_baseline else total_norm_status }}</td>
                </tr>
                <tr>
                    <td class="parameter-name">肌少症功能风险等级</td>
                    <td class="{{ risk_css }}">{{ risk_level_cn }}</td>
                    <td>低风险（≥80分）</td>
                    <td class="{{ risk_css }}">{{ risk_status }}（跌倒风险评分 {{ "%.2f"|format(fall_risk_score) }}）</td>
                </tr>
                <tr>
                    <td class="parameter-name">本次完成测试项目</td>
                    <td>{{ completed_trial_count }} / {{ total_trial_count }} 项</td>
                    <td>完整 6 项协议</td>
                    <td class="status-normal">采集有效帧 {{ total_frames }} 帧</td>
                </tr>
            </tbody>
        </table>

        <div class="body-map-section">
            {{ body_svg|safe }}
        </div>

        <div class="subsection-title">1.1 分项测试项目汇总</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:22%;">测试项目</th>
                    <th style="width:16%;">时长 / 帧数</th>
                    <th style="width:38%;">核心实测结果</th>
                    <th style="width:12%;">风险评级</th>
                    <th style="width:12%;">状态</th>
                </tr>
            </thead>
            <tbody>
                {% for tr in trial_summary_rows %}
                <tr>
                    <td class="parameter-name">{{ tr.name }}</td>
                    <td>{{ tr.duration_frames }}</td>
                    <td class="td-left">{{ tr.result }}</td>
                    <td class="{{ tr.css }}">{{ tr.risk }}</td>
                    <td class="{{ tr.css }}">{{ tr.status_text }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table>

        <!-- 二、足底压力分布热力图与三区力学分析（原 V1 王牌可视化升级为真实清洗数据渲染） -->
        {% if plantar_heatmap_b64 %}
        <div class="section-header">二、足底压力分布热力图与三区力学分析</div>
        <div class="visual-block">
            <div class="chart-container">
                <img class="chart-image" src="data:image/png;base64,{{ plantar_heatmap_b64 }}" alt="真实足底压力分布热力图">
            </div>
            {% if plantar_features %}
            <div class="feature-box">
                <div class="feature-box-title">足底压力分布实测特征：</div>
                <ul class="feature-list">
                    {% for feat in plantar_features %}
                    <li><strong>{{ feat.zone }}：</strong>{{ feat.detail }}</li>
                    {% endfor %}
                </ul>
            </div>
            {% endif %}
        </div>
        {% endif %}

        <!-- 三、步态左右对比分析与下肢功能核心参数双标准对照表 -->
        <div class="section-header">三、步态左右对比与下肢功能核心参数双标准对照</div>
        {% if gait_lr_rows %}
        <div class="subsection-title">3.1 步态相位与多动作左右脚承重对比表</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:20%;">参数</th>
                    <th style="width:10%;">左 / 右</th>
                    <th style="width:22%;">实测数值</th>
                    <th style="width:20%;">普通人参考范围</th>
                    <th style="width:10%;">单位</th>
                    <th style="width:18%;">评估状态</th>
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

        <div class="subsection-title">3.2 下肢功能核心参数双标准对照表</div>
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

        <!-- 四、平衡功能专项分析与 COP 压力中心轨迹 -->
        <div class="section-header">四、平衡功能专项分析与 COP 压力中心轨迹</div>
        <table class="parameters-table">
            <thead>
                <tr>
                    <th style="width:26%;">平衡评估参数</th>
                    <th style="width:28%;">本次实测数值</th>
                    <th style="width:18%;">参考范围</th>
                    <th style="width:10%;">单位</th>
                    <th style="width:18%;">评估结论</th>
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
            <img class="chart-image" src="data:image/png;base64,{{ cop_trajectory_b64 }}" alt="静立与单腿COP压力中心轨迹图">
        </div>
        {% endif %}

        <!-- 五、动作动力学过程波形、七维度对比与历次评估趋势 -->
        <div class="section-header">五、动作动力学过程波形与七维度功能评估</div>
        {% if action_waveforms_b64 %}
        <div class="chart-container">
            <div class="chart-title">本次动态动作足底负荷时序波形（已自动清洗干扰段）</div>
            <img class="chart-image" src="data:image/png;base64,{{ action_waveforms_b64 }}" alt="动作动力学过程波形图">
        </div>
        {% endif %}

        <div class="chart-container">
            <img class="chart-image" src="data:image/png;base64,{{ dim_chart_b64 }}" alt="七维度功能得分对比">
        </div>

        {% if trend_charts %}
        <div class="history-section">
            <div class="history-title">评估历史与双标准康复改善趋势</div>
            {% for chart in trend_charts %}
            <div class="chart-container">
                <div class="chart-title">{{ chart.title }}</div>
                <img class="chart-image" src="data:image/png;base64,{{ chart.image_b64 }}" alt="{{ chart.title }}">
            </div>
            {% endfor %}
        </div>
        {% endif %}

        <!-- 六、综合评估结论（双标准分析 + 原 V1 主要异常发现清单） -->
        <div class="evaluation-section">
            <div class="evaluation-title">六、综合评估结论（双标准分析）：</div>
            {% for line in conclusions %}
            <div class="evaluation-item">{{ loop.index }}. {{ line }}</div>
            {% endfor %}
            {% if abnormal_findings %}
            <div class="abnormal-box">
                <div class="abnormal-box-title">主要异常发现：</div>
                <ul>
                    {% for item in abnormal_findings %}
                    <li>{{ item }}</li>
                    {% endfor %}
                </ul>
            </div>
            {% endif %}
        </div>

        <!-- 七、专业医学建议 + 肌少症个体化康复训练处方 -->
        {% if medical_advice %}
        <div class="medical-advice-box">
            <h4>专业医学评估与干预建议</h4>
            <ul class="medical-advice-list">
                {% for adv in medical_advice %}
                <li>{{ adv }}</li>
                {% endfor %}
            </ul>
        </div>
        {% endif %}

        <div class="recommendations-section">
            <div class="recommendations-title">肌少症下肢功能改良与康复训练处方</div>
            {% for rec in recommendations %}
            <div class="recommendation-item">
                <div class="recommendation-category">■ {{ loop.index }}. {{ rec.category }}：</div>
                <div class="recommendation-content">{{ rec.content }}</div>
            </div>
            {% endfor %}
        </div>

        <!-- 辅助参考说明与三栏医师签名（绑定防拆页） -->
        <div class="report-footer-block">
            <div class="footnote">
                <p><strong>【参考指标、校验指纹与临床免责说明】</strong>
                {% if sls_cop_note %}{{ sls_cop_note }} {% endif %}
                本报告基于单张柔性纤维足底压力传感垫（JQGY-YL-295，1650×900mm，45Hz）采集之真实足底负荷与分布信号，
                经自动边缘误踩过滤、空垫静默裁切与上/下垫路过脚步清洗后分析生成；
                五次坐站 12s 界值参考 AWGS 2019，单腿站立 5s 防跌倒警戒线参考 Vellas 1997（单侧计时上限 15s）。
                本结果仅作康复评估与下肢功能训练方案辅助参考，不作为独立临床诊断依据。
                <strong>数据防篡改校验码（SHA-256）：{{ integrity_code }}</strong>。</p>
            </div>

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
    """将双标准综合报告数据模型渲染为完整离线 HTML 字符串。"""
    patient = report_data["patient"]
    session = report_data["session"]
    am = report_data["action_metrics"]
    quiet = am.get("quiet_stand") or {}
    sls = am.get("single_leg") or {}
    visuals = report_data.get("visuals") or {}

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
            sls_cop_note = "单腿支撑脚 COP 参考：" + "；".join(parts) + "。"

    compare_mode = (
        f"普通人标准 + {report_data['compared_label']}"
        if report_data["has_baseline"]
        else "普通人标准（首次建档）"
    )
    eval_date = str(session.get("created_time") or datetime.now().isoformat())[:16].replace("T", " ")
    report_no = session.get("session_code") or f"RS-{uuid.uuid4().hex[:8]}"
    visit_code = str(report_no).split("-")[-1] if "-" in str(report_no) else str(report_no)[-8:]
    integrity_code = compute_report_integrity_code(report_data)

    return REPORT_HTML_TEMPLATE.render(
        report_no=report_no,
        visit_code=visit_code,
        integrity_code=integrity_code,
        patient=patient,
        eval_date=eval_date,
        visit_number=session.get("visit_number", 1),
        compare_mode_desc=compare_mode,
        baseline_load_desc=bl_desc,
        total_score=report_data["total_score"],
        total_norm_status=report_data.get("total_norm_status", ""),
        total_norm_css=report_data["total_norm_css"],
        total_change_text=report_data.get("total_change_text", ""),
        total_change_css=report_data.get("total_change_css", "normal-value"),
        risk_level_cn=report_data.get("risk_level_cn", "中度风险"),
        risk_css=report_data.get("risk_css", "status-warning"),
        risk_status=report_data.get("risk_status", "需关注"),
        fall_risk_score=report_data.get("fall_risk_score", 0.30),
        completed_trial_count=report_data.get("completed_trial_count", 0),
        total_trial_count=report_data.get("total_trial_count", 6),
        total_frames=report_data.get("total_frames", 0),
        body_svg=body_svg,
        trial_summary_rows=report_data.get("trial_summary_rows") or [],
        plantar_heatmap_b64=visuals.get("plantar_heatmap_b64"),
        plantar_features=visuals.get("plantar_features") or [],
        gait_lr_rows=report_data.get("gait_lr_rows") or [],
        table_rows=report_data["table_rows"],
        balance_rows=report_data.get("balance_rows") or [],
        cop_trajectory_b64=visuals.get("cop_trajectory_b64"),
        action_waveforms_b64=visuals.get("action_waveforms_b64"),
        has_baseline=report_data["has_baseline"],
        compared_label=report_data["compared_label"],
        dim_chart_b64=dim_chart_b64,
        conclusions=report_data["conclusions"],
        abnormal_findings=report_data.get("abnormal_findings") or [],
        medical_advice=report_data.get("medical_advice") or [],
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

    with tempfile.TemporaryDirectory(prefix="sarc_pdf_profile_") as user_data_dir:
        cmd = _build_chromium_print_cmd(browser_exe, user_data_dir, pdf_path, uri, "--headless=new")
        rc = _run_cancellable_process(cmd, timeout_sec=timeout_sec, cancel=cancel, creationflags=creationflags)
        if rc == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1024:
            return True
        # 兼容旧版 Edge 不识别 --headless=new 时降级为 --headless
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
    keep_html: bool = False,
    cancel: Optional[threading.Event] = None,
) -> Tuple[str, Optional[str]]:
    """
    渲染并导出正式 A4 PDF 报告（商业版默认不落盘保留明文 HTML 副本）。
    返回：(pdf_path_str, html_path_str_or_none)。
    """
    now = datetime.now()
    base_dir = Path(output_dir) if output_dir else (Path.cwd() / "tmp" / now.strftime("%Y-%m-%d") / "reports")
    base_dir.mkdir(parents=True, exist_ok=True)

    raw_name = str(report_data["patient"].get("name") or "患者")
    safe_name = sanitize_filename(raw_name, default="患者", max_len=48)
    visit = report_data["session"].get("visit_number", 1)
    stem = f"{safe_name}-第{visit}次评估报告-{now:%Y%m%d_%H%M%S}-{uuid.uuid4().hex[:6]}"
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

    saved_html: Optional[str] = None
    if keep_html:
        html_path = base_dir / f"{stem}.html"
        pdf_ok = _render_from_html_file(html_path)
        saved_html = str(html_path.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="sarc_pdf_html_") as html_tmp_dir:
            temp_html = Path(html_tmp_dir) / f"{stem}.html"
            pdf_ok = _render_from_html_file(temp_html)

    if not pdf_ok:
        raise RuntimeError("PDF 报告导出失败：未能通过 Edge/Chrome 或 ReportLab 生成有效 PDF")

    return str(pdf_path.resolve()), saved_html
