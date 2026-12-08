"""SarcNeuro Edge 综合 HTML 报告。"""
from datetime import datetime

from jinja2 import Environment, StrictUndefined


RISK_LABELS = {"LOW": "低风险", "MEDIUM": "中风险", "HIGH": "高风险", "CRITICAL": "严重风险"}
TEST_LABELS = {
    "COMPREHENSIVE": "综合评估", "GAIT": "步态分析", "BALANCE": "平衡测试",
    "WALK_4_LAPS": "步道4圈", "WALK_7_LAPS": "步道7圈",
    "STAND_LEFT": "左脚站立", "STAND_RIGHT": "右脚站立", "SIT_TO_STAND_5": "起坐5次",
}


REPORT = Environment(autoescape=True, undefined=StrictUndefined).from_string("""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>肌少症智能分析报告</title>
    <style>
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }
        
        body {
            font-family: 'SimSun', '宋体', serif;
            font-size: 12pt;
            line-height: 1.5;
            color: black;
            background: white;
        }
        
        .medical-report {
            max-width: 210mm;
            margin: 0 auto;
            background: white;
            padding: 20mm;
        }
        
        /* 报告头部 */
        .report-header {
            text-align: center;
            margin-bottom: 30px;
            border-bottom: 2px solid black;
            padding-bottom: 20px;
        }
        
        .report-number {
            text-align: right;
            font-size: 10pt;
            margin-bottom: 10px;
        }
        
        .hospital-name {
            font-size: 18pt;
            font-weight: bold;
            margin-bottom: 8px;
        }
        
        .report-title {
            font-size: 16pt;
            font-weight: bold;
            margin-bottom: 20px;
        }
        
        /* 患者信息头部 */
        .patient-info-header {
            margin-top: 15px;
        }
        
        .info-row {
            display: flex;
            justify-content: space-between;
            margin-bottom: 8px;
            border-bottom: 1px solid #ddd;
            padding-bottom: 5px;
        }
        
        .info-item {
            flex: 1;
            display: flex;
            gap: 10px;
        }
        
        .info-item .label {
            font-weight: bold;
            min-width: 60px;
        }
        
        .info-item .value {
            border-bottom: 1px solid #999;
            min-width: 80px;
            padding-bottom: 2px;
        }
        
        /* 检测参数与结果 */
        .parameters-table {
            width: 100%;
            border-collapse: collapse;
            margin: 20px 0;
            border: 2px solid #000;
        }
        
        .parameters-table th,
        .parameters-table td {
            border: 1px solid #000;
            padding: 8px 12px;
            text-align: center;
            vertical-align: middle;
        }
        
        .parameters-table th {
            background-color: #f5f5f5;
            font-weight: bold;
        }
        
        /* 评估结论样式 */
        .evaluation-section {
            margin: 30px 0;
            padding: 20px;
            background: #f8f9fa;
            border-radius: 8px;
        }
        
        .evaluation-title {
            font-size: 18px;
            font-weight: bold;
            margin-bottom: 15px;
            color: #333;
        }
        
        .evaluation-section ul {
            padding-left: 1.5em;
        }

        /* 签名区域 */
        .signature-section {
            margin-top: 50px;
            display: flex;
            justify-content: space-around;
        }
        
        .signature-item {
            text-align: center;
        }
        
        .signature-line {
            width: 120px;
            height: 1px;
            border-bottom: 1px solid #333;
            margin: 30px auto 10px;
        }
        
        @media print {
            body { padding: 0; }
            .medical-report { max-width: none; }
        }
    </style>
</head>
<body>
    <div class="medical-report">
        <!-- 报告头部 -->
        <div class="report-header">
            <div class="report-number">RS-{{ report_id[:8] }}</div>
            <h1 class="hospital-name">肌智神护 AI 平台</h1>
            <h2 class="report-title">肌少症智能分析报告（综合）</h2>
            
            <!-- 患者基本信息 -->
            <div class="patient-info-header">
                <div class="info-row">
                    <div class="info-item">
                        <span class="label">姓名</span>
                        <span class="value">{{ patient.name }}</span>
                    </div>
                    <div class="info-item">
                        <span class="label">性别</span>
                        <span class="value">{{ '男' if patient.gender == 'MALE' else '女' }}</span>
                    </div>
                    <div class="info-item">
                        <span class="label">年龄</span>
                        <span class="value">{{ patient.age }}岁</span>
                    </div>
                    <div class="info-item">
                        <span class="label">日期</span>
                        <span class="value">{{ generation_time }}</span>
                    </div>
                </div>
                <div class="info-row">
                    <div class="info-item">
                        <span class="label">测试类型</span>
                        <span class="value">{{ test_type }}</span>
                    </div>
                    <div class="info-item">
                        <span class="label">数据点</span>
                        <span class="value">{{ total_data_points }}个</span>
                    </div>
                </div>
            </div>
        </div>


        <section class="evaluation-section">
            <h3 class="evaluation-title">本次综合评估</h3>
            <p>综合评分 {{ "%.1f"|format(summary.overall_score) }} / 100</p>
            <p>风险等级 {{ risks[summary.risk_level] }}</p>
            <p>算法置信度 {{ "%.1f"|format(summary.confidence * 100) }}%</p>
            <p>完成分析 {{ all_results|length }} 项，失败 {{ failures|length }} 项。</p>
        </section>

        <h3>各项检测结果</h3>
        <table class="parameters-table">
            <thead><tr><th>检测文件</th><th>有效帧</th><th>时长（秒）</th><th>评分</th><th>风险等级</th></tr></thead>
            <tbody>
            {% for result in all_results %}
            <tr><td>{{ result.filename }}</td><td>{{ result.data_points }}</td>
                <td>{{ "%.2f"|format(result.test_duration) }}</td>
                <td>{{ "%.1f"|format(result.analysis.overall_score) }}</td>
                <td>{{ risks[result.analysis.risk_level] }}</td></tr>
            {% endfor %}
            </tbody>
        </table>
        {% for result in all_results %}
        <section class="evaluation-section">
            <h3 class="evaluation-title">{{ result.test_name }}</h3>
            <table class="parameters-table">
                <thead><tr><th>算法估算指标</th><th>本次结果</th></tr></thead>
                <tbody>
                <tr><td>步速</td><td>{{ "%.2f"|format(result.analysis.gait_analysis.walking_speed) }} m/s</td></tr>
                <tr><td>步长</td><td>{{ "%.1f"|format(result.analysis.gait_analysis.step_length) }} cm</td></tr>
                <tr><td>步频</td><td>{{ "%.1f"|format(result.analysis.gait_analysis.cadence) }} 步/分钟</td></tr>
                <tr><td>站立相 / 摆动相</td><td>{{ "%.1f"|format(result.analysis.gait_analysis.stance_phase) }}% / {{ "%.1f"|format(result.analysis.gait_analysis.swing_phase) }}%</td></tr>
                <tr><td>压力中心累计位移</td><td>{{ "%.2f"|format(result.analysis.balance_analysis.cop_displacement) }} 网格单位</td></tr>
                <tr><td>压力中心摆动面积</td><td>{{ "%.2f"|format(result.analysis.balance_analysis.sway_area) }} 平方网格单位</td></tr>
                </tbody>
            </table>
            <p>{{ result.analysis.interpretation }}</p>
            {% if result.analysis.abnormalities %}<h4>异常指标</h4><ul>
            {% for item in result.analysis.abnormalities %}<li>{{ item }}</li>{% endfor %}</ul>{% endif %}
            {% if result.analysis.recommendations %}<h4>分析建议</h4><ul>
            {% for item in result.analysis.recommendations %}<li>{{ item }}</li>{% endfor %}</ul>{% endif %}
        </section>
        {% endfor %}
        {% if failures %}
        <section class="evaluation-section">
            <h3 class="evaluation-title">未计入综合评估的文件</h3>
            <ul>{% for item in failures %}<li>{{ item.filename }}（{{ item.error }}）</li>{% endfor %}</ul>
        </section>
        {% endif %}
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
</body>
</html>
""")


def generate_enhanced_comprehensive_report(patient, all_results, test_type, report_id, summary, failures):
    return REPORT.render(
        patient=patient,
        all_results=all_results,
        test_type=TEST_LABELS.get(test_type, test_type),
        report_id=report_id,
        summary=summary,
        failures=failures,
        risks=RISK_LABELS,
        generation_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        total_data_points=sum(result["data_points"] for result in all_results),
    )
