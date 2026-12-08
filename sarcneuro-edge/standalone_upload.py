#!/usr/bin/env python3
"""
SarcNeuro Edge 独立多文件上传界面
完全独立，不依赖复杂模块
"""
import asyncio
import json
import math
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import List

import uvicorn
from fastapi import FastAPI, File, UploadFile, Form, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from core.analyzer import SarcNeuroAnalyzer, PatientInfo
from enhanced_report_template import generate_enhanced_comprehensive_report

app = FastAPI(title="SarcNeuro Edge 独立上传界面", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 获取当前工作目录，处理打包后的路径
if os.getenv("SARCNEURO_DATA_DIR"):
    # 打包后的环境，使用可写目录
    current_dir = Path(os.getenv("SARCNEURO_DATA_DIR"))
else:
    # 开发环境
    current_dir = Path(__file__).parent

reports_dir = current_dir / "reports"
reports_dir.mkdir(parents=True, exist_ok=True)

# 挂载静态文件服务
app.mount("/reports", StaticFiles(directory=str(reports_dir)), name="reports")

analyzer = SarcNeuroAnalyzer()
tasks = {}


class UploadTask:
    def __init__(self, task_id: str, files: List[dict], patient_info: dict, test_type: str = "COMPREHENSIVE"):
        self.task_id = task_id
        self.files = files
        self.patient_info = patient_info
        self.test_type = test_type
        self.status = "PENDING"
        self.progress = 0
        self.current_file = 0
        self.total_files = len(files)
        self.results = []
        self.summary = {}
        self.error = None
        self.comprehensive_report_id = None
        self.comprehensive_report_url = None
        self.start_time = datetime.now()
        self.end_time = None

    def status_response(self):
        return {
            "task_id": self.task_id,
            "status": self.status,
            "progress": self.progress,
            "current_file": self.current_file,
            "total_files": self.total_files,
            "results": self.results,
            "comprehensive_report_url": self.comprehensive_report_url,
            "comprehensive_report_id": self.comprehensive_report_id,
            "error": self.error,
            **self.summary,
        }


def optional_measurement(value):
    # 兼容历史桌面端将数据库 NULL 转为字符串的请求。
    if value is None or str(value).strip().lower() in ("", "none", "null"):
        return None
    measurement = float(value)
    if not math.isfinite(measurement) or measurement <= 0:
        raise ValueError("身高和体重须为正数")
    return measurement


def analyze_file(file_info, patient, test_type):
    filename = file_info["filename"]
    points = analyzer.parse_csv_data(file_info["content"])
    duration = points[-1].time - points[0].time
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("至少需要两个时间不同的有效压力帧")
    if not any(any(point.data) for point in points):
        raise ValueError("检测文件中没有有效的压力信号")
    return {
        "filename": filename,
        "test_name": Path(filename).stem,
        "analysis": analyzer.comprehensive_analysis(points, patient, test_type),
        "data_points": len(points),
        "test_duration": duration,
    }


def summarize_results(results):
    risks = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
    analyses = [result["analysis"] for result in results]
    return {
        "overall_score": round(sum(a.overall_score for a in analyses) / len(analyses), 1),
        "risk_level": max((a.risk_level for a in analyses), key=risks.index),
        "confidence": sum(a.confidence for a in analyses) / len(analyses),
    }


def save_report(patient, valid_results, test_type, report_id, summary, failures):
    html = generate_enhanced_comprehensive_report(
        patient, valid_results, test_type, report_id, summary, failures
    )
    filename = f"comprehensive_report_{report_id}.html"
    destination = reports_dir / filename
    temporary = destination.with_suffix(".tmp")
    try:
        temporary.write_text(html, encoding="utf-8")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return f"/reports/{filename}"


async def process_files(task: UploadTask):
    task.status = "PROCESSING"
    try:
        patient = PatientInfo(
            name=task.patient_info["name"],
            age=int(task.patient_info["age"]),
            gender=task.patient_info["gender"].upper(),
            height=optional_measurement(task.patient_info.get("height")),
            weight=optional_measurement(task.patient_info.get("weight")),
        )
        valid_results = []
        failures = []
        for index, file_info in enumerate(task.files, 1):
            task.current_file = index
            try:
                if file_info.get("error"):
                    raise ValueError(file_info["error"])
                result = await asyncio.to_thread(analyze_file, file_info, patient, task.test_type)
                valid_results.append(result)
                analysis = result["analysis"]
                task.results.append({
                    "status": "SUCCESS", "filename": result["filename"], "test_name": result["test_name"],
                    "data_points": result["data_points"], "analysis_summary": {
                        "overall_score": analysis.overall_score, "risk_level": analysis.risk_level,
                        "confidence": analysis.confidence,
                    },
                })
            except Exception as exc:
                failure = {"filename": file_info["filename"], "status": "FAILED", "error": str(exc)}
                failures.append(failure)
                task.results.append(failure)
            task.progress = int(index * 90 / task.total_files)

        if not valid_results:
            raise ValueError("没有文件通过分析，请查看各文件的失败原因")
        summary = summarize_results(valid_results)
        report_id = str(uuid.uuid4())
        url = await asyncio.to_thread(
            save_report, patient, valid_results, task.test_type, report_id, summary, failures
        )
        task.summary = summary
        task.comprehensive_report_id = report_id
        task.comprehensive_report_url = url
        task.status = "PARTIAL" if failures else "COMPLETED"
    except Exception as exc:
        task.error = str(exc)
        task.status = "FAILED"
    finally:
        task.files.clear()
        task.progress = 100
        task.end_time = datetime.now()


@app.get("/", response_class=HTMLResponse)
async def index():
    return """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <title>SarcNeuro Edge - 多文件上传</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body { font-family: Arial, sans-serif; background: #f0f2f5; padding: 20px; }
        .container { max-width: 900px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 12px rgba(0,0,0,0.1); }
        h1 { color: #1890ff; text-align: center; margin-bottom: 30px; font-size: 2em; }
        .form-section { background: #fafafa; padding: 25px; border-radius: 8px; margin-bottom: 20px; border: 1px solid #d9d9d9; }
        .form-row { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 20px; margin-bottom: 20px; }
        .form-group { margin-bottom: 15px; }
        label { display: block; margin-bottom: 8px; font-weight: 600; color: #333; }
        input, select { width: 100%; padding: 12px; border: 1px solid #d9d9d9; border-radius: 6px; font-size: 14px; }
        input:focus, select:focus { outline: none; border-color: #1890ff; box-shadow: 0 0 0 2px rgba(24,144,255,0.2); }
        .upload-area { border: 2px dashed #1890ff; border-radius: 8px; padding: 50px; text-align: center; background: #f6ffed; cursor: pointer; transition: all 0.3s; }
        .upload-area:hover { background: #f0f9ff; border-color: #40a9ff; }
        .upload-area.dragover { background: #e6fffb; border-color: #13c2c2; }
        .file-list { margin-top: 20px; max-height: 200px; overflow-y: auto; }
        .file-item { display: flex; justify-content: space-between; align-items: center; padding: 12px; background: white; border: 1px solid #f0f0f0; border-radius: 6px; margin-bottom: 8px; }
        .file-name { font-weight: 500; color: #333; }
        .file-size { color: #8c8c8c; font-size: 12px; }
        .remove-btn { background: #ff4d4f; color: white; border: none; padding: 6px 12px; border-radius: 4px; cursor: pointer; font-size: 12px; }
        .remove-btn:hover { background: #ff7875; }
        .btn { padding: 14px 28px; background: #1890ff; color: white; border: none; border-radius: 6px; font-size: 16px; cursor: pointer; margin-right: 12px; transition: background 0.3s; }
        .btn:hover { background: #40a9ff; }
        .btn:disabled { background: #d9d9d9; cursor: not-allowed; }
        .btn-secondary { background: #f5f5f5; color: #333; }
        .btn-secondary:hover { background: #e6f7ff; }
        .progress-section { display: none; margin-top: 25px; padding: 25px; background: #e6f7ff; border-radius: 8px; border-left: 4px solid #1890ff; }
        .progress-bar { width: 100%; height: 24px; background: #f0f0f0; border-radius: 12px; overflow: hidden; margin: 15px 0; }
        .progress-fill { height: 100%; background: linear-gradient(90deg, #1890ff, #69c0ff); transition: width 0.3s ease; width: 0%; border-radius: 12px; }
        .progress-info { display: grid; grid-template-columns: repeat(4, 1fr); gap: 20px; }
        .progress-item { text-align: center; padding: 15px; background: white; border-radius: 6px; border: 1px solid #e8f4f8; }
        .progress-label { font-size: 12px; color: #8c8c8c; margin-bottom: 5px; }
        .progress-value { font-size: 18px; font-weight: 600; color: #1890ff; }
        .results-section { display: none; margin-top: 25px; padding: 25px; background: #f6ffed; border-radius: 8px; border-left: 4px solid #52c41a; }
        .result-item { background: white; padding: 20px; margin: 15px 0; border-radius: 8px; border: 1px solid #e8f5e8; }
        .result-item.error { border-color: #ffccc7; background: #fff2f0; }
        .result-header { display: flex; justify-content: between; align-items: center; margin-bottom: 12px; }
        .result-title { font-weight: 600; color: #333; font-size: 16px; }
        .result-stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 15px; margin-top: 12px; }
        .result-stat { text-align: center; padding: 10px; background: #fafafa; border-radius: 4px; }
        .stat-label { font-size: 11px; color: #8c8c8c; margin-bottom: 3px; }
        .stat-value { font-weight: 600; color: #1890ff; }
        .demo-section { background: #fff7e6; padding: 20px; border-radius: 8px; margin-bottom: 20px; border-left: 4px solid #fa8c16; }
        .demo-title { color: #d46b08; margin-bottom: 12px; font-weight: 600; }
    </style>
</head>
<body>
    <div class="container">
        <h1>[AI] SarcNeuro Edge - 多文件分析</h1>
        
        <div class="demo-section">
            <div class="demo-title">🎯 演示数据生成</div>
            <p>如果没有测试数据，可以生成演示文件进行测试</p>
            <button class="btn btn-secondary" onclick="generateDemo()">生成演示文件</button>
        </div>
        
        <form id="uploadForm">
            <div class="form-section">
                <div class="form-row">
                    <div class="form-group">
                        <label>患者姓名 *</label>
                        <input type="text" id="patientName" required placeholder="请输入患者姓名">
                    </div>
                    <div class="form-group">
                        <label>年龄 *</label>
                        <input type="number" id="patientAge" min="1" max="120" required placeholder="年龄">
                    </div>
                    <div class="form-group">
                        <label>性别 *</label>
                        <select id="patientGender" required>
                            <option value="">请选择</option>
                            <option value="MALE">男</option>
                            <option value="FEMALE">女</option>
                        </select>
                    </div>
                </div>
                
                <div class="form-row">
                    <div class="form-group">
                        <label>身高 (cm)</label>
                        <input type="number" id="patientHeight" min="50" max="250" step="0.1" placeholder="可选">
                    </div>
                    <div class="form-group">
                        <label>体重 (kg)</label>
                        <input type="number" id="patientWeight" min="10" max="300" step="0.1" placeholder="可选">
                    </div>
                    <div class="form-group">
                        <label>测试类型</label>
                        <select id="testType">
                            <option value="COMPREHENSIVE">综合评估</option>
                            <option value="WALK_4_LAPS">步道4圈</option>
                            <option value="WALK_7_LAPS">步道7圈</option>
                            <option value="STAND_LEFT">左脚站立</option>
                            <option value="STAND_RIGHT">右脚站立</option>
                            <option value="SIT_TO_STAND_5">起坐5次</option>
                        </select>
                    </div>
                </div>
                
                <div class="form-group">
                    <label>选择多个CSV文件 *</label>
                    <div class="upload-area" onclick="document.getElementById('files').click()">
                        <input type="file" id="files" multiple accept=".csv" style="display:none">
                        <h3>📁 点击选择多个CSV文件</h3>
                        <p>或拖拽文件到此区域 • 支持多文件批量上传</p>
                    </div>
                    <div id="fileList" class="file-list"></div>
                </div>
            </div>
            
            <button type="submit" class="btn" id="submitBtn">[START] 开始批量分析</button>
            <button type="button" class="btn btn-secondary" onclick="resetAll()">[REFRESH] 重置</button>
        </form>
        
        <div id="progressSection" class="progress-section">
            <h3>📊 分析进度</h3>
            <div class="progress-bar">
                <div class="progress-fill" id="progressFill"></div>
            </div>
            <div class="progress-info">
                <div class="progress-item">
                    <div class="progress-label">状态</div>
                    <div class="progress-value" id="statusText">准备中</div>
                </div>
                <div class="progress-item">
                    <div class="progress-label">进度</div>
                    <div class="progress-value" id="progressText">0%</div>
                </div>
                <div class="progress-item">
                    <div class="progress-label">当前文件</div>
                    <div class="progress-value" id="fileText">0/0</div>
                </div>
                <div class="progress-item">
                    <div class="progress-label">预计剩余</div>
                    <div class="progress-value" id="timeText">--</div>
                </div>
            </div>
            
            <!-- 详细处理步骤 -->
            <div style="margin-top: 20px; padding: 15px; background: white; border-radius: 6px; border: 1px solid #e8f4f8;">
                <h4 style="color: #1890ff; margin-bottom: 10px;">[REFRESH] 当前处理步骤</h4>
                <div id="processingSteps" style="font-size: 14px; color: #666;">
                    <p>⏳ 等待开始处理...</p>
                </div>
            </div>
            
            <!-- 分析详情 -->
            <div style="margin-top: 15px; padding: 15px; background: #f6ffed; border-radius: 6px; border: 1px solid #b7eb8f;">
                <h4 style="color: #52c41a; margin-bottom: 10px;">[AI] AI分析引擎</h4>
                <div style="font-size: 13px; color: #666;">
                    <p>[OK] 32x32压力传感器数据解析</p>
                    <p>[OK] 步态特征智能提取</p>
                    <p>[OK] 平衡能力综合评估</p>
                    <p>[OK] 肌少症风险分析</p>
                    <p>[OK] 专业医疗报告生成</p>
                </div>
            </div>
        </div>
        
        <div id="resultsSection" class="results-section">
            <h3>[OK] 分析完成</h3>
            <div id="resultsList"></div>
        </div>
    </div>
    
    <script>
        let selectedFiles = [];
        let currentTaskId = null;
        let progressTimer = null;
        
        // 文件选择
        document.getElementById('files').addEventListener('change', function(e) {
            selectedFiles = Array.from(e.target.files);
            updateFileList();
        });
        
        // 拖拽支持
        const uploadArea = document.querySelector('.upload-area');
        uploadArea.addEventListener('dragover', (e) => {
            e.preventDefault();
            uploadArea.classList.add('dragover');
        });
        uploadArea.addEventListener('dragleave', () => {
            uploadArea.classList.remove('dragover');
        });
        uploadArea.addEventListener('drop', (e) => {
            e.preventDefault();
            uploadArea.classList.remove('dragover');
            const files = Array.from(e.dataTransfer.files).filter(f => f.name.toLowerCase().endsWith('.csv'));
            selectedFiles = files;
            updateFileList();
        });
        
        function updateFileList() {
            const fileList = document.getElementById('fileList');
            fileList.innerHTML = '';
            
            selectedFiles.forEach((file, index) => {
                const div = document.createElement('div');
                div.className = 'file-item';
                div.innerHTML = `
                    <div>
                        <div class="file-name">${file.name}</div>
                        <div class="file-size">${(file.size/1024).toFixed(1)} KB</div>
                    </div>
                    <button type="button" class="remove-btn" onclick="removeFile(${index})">移除</button>
                `;
                fileList.appendChild(div);
            });
        }
        
        function removeFile(index) {
            selectedFiles.splice(index, 1);
            updateFileList();
        }
        
        // 表单提交
        document.getElementById('uploadForm').addEventListener('submit', async function(e) {
            e.preventDefault();
            
            if (selectedFiles.length === 0) {
                alert('请至少选择一个CSV文件');
                return;
            }
            
            const formData = new FormData();
            selectedFiles.forEach(file => formData.append('files', file));
            formData.append('patient_name', document.getElementById('patientName').value);
            formData.append('patient_age', document.getElementById('patientAge').value);
            formData.append('patient_gender', document.getElementById('patientGender').value);
            formData.append('patient_height', document.getElementById('patientHeight').value || '');
            formData.append('patient_weight', document.getElementById('patientWeight').value || '');
            formData.append('test_type', document.getElementById('testType').value);
            
            try {
                const submitBtn = document.getElementById('submitBtn');
                submitBtn.disabled = true;
                submitBtn.textContent = '⏳ 提交中...';
                
                const response = await fetch('/upload', {
                    method: 'POST',
                    body: formData
                });
                
                const result = await response.json();
                
                if (response.ok && result.status === 'success') {
                    currentTaskId = result.task_id;
                    showProgress();
                    startProgressTracking();
                    alert(`[OK] 成功提交 ${result.total_files} 个文件！`);
                } else {
                    throw new Error(result.detail || '提交失败');
                }
            } catch (error) {
                alert('❌ 提交失败: ' + error.message);
            } finally {
                const submitBtn = document.getElementById('submitBtn');
                submitBtn.disabled = false;
                submitBtn.textContent = '[START] 开始批量分析';
            }
        });
        
        function showProgress() {
            document.getElementById('progressSection').style.display = 'block';
            document.getElementById('resultsSection').style.display = 'none';
        }
        
        function showResults(data) {
            document.getElementById('progressSection').style.display = 'none';
            document.getElementById('resultsSection').style.display = 'block';
            
            const resultsList = document.getElementById('resultsList');
            resultsList.innerHTML = '';
            
            // 如果有综合报告，显示综合报告按钮
            if (data.comprehensive_report_url) {
                const comprehensiveDiv = document.createElement('div');
                const successCount = data.results.filter(result => result.status === 'SUCCESS').length;
                comprehensiveDiv.style.cssText = 'text-align:center; margin-bottom:30px; padding:20px; background:#f6ffed; border-radius:10px; border:2px solid #52c41a;';
                comprehensiveDiv.innerHTML = `
                    <h3 style="color:#52c41a; margin-bottom:15px;">${data.status === 'PARTIAL' ? '部分检测文件分析失败' : '分析完成'}</h3>
                    <a href="${data.comprehensive_report_url}" target="_blank" class="btn" style="background:#52c41a; font-size:18px; padding:20px 40px;">
                        📊 查看综合测试报告
                    </a>
                    <p style="margin-top:15px; color:#666;">${successCount} / ${data.results.length} 项检测已计入综合评估</p>
                `;
                resultsList.appendChild(comprehensiveDiv);
            }
            
            // 显示各个测试的摘要信息
            const summaryTitle = document.createElement('h4');
            summaryTitle.textContent = '📋 各项测试摘要';
            summaryTitle.style.cssText = 'margin:20px 0 15px 0; color:#333;';
            resultsList.appendChild(summaryTitle);
            
            data.results.forEach(result => {
                const div = document.createElement('div');
                div.className = `result-item ${result.status === 'SUCCESS' ? '' : 'error'}`;
                div.style.cssText = 'background:#f8f9fa; padding:15px; margin-bottom:10px; border-radius:8px; border-left:4px solid ' + 
                    (result.status === 'SUCCESS' ? '#52c41a' : '#ff4d4f') + ';';
                
                if (result.status === 'SUCCESS') {
                    div.innerHTML = `
                        <div style="display:flex; justify-content:space-between; align-items:center;">
                            <div>
                                <strong>${result.test_name || result.filename}</strong>
                                <span style="color:#666; margin-left:10px;">[OK] 分析成功</span>
                            </div>
                            <div style="text-align:right;">
                                <span style="color:#1890ff; font-weight:bold; font-size:18px;">${result.analysis_summary.overall_score}分</span>
                                <span style="margin-left:10px; color:#666;">风险：${result.analysis_summary.risk_level}</span>
                            </div>
                        </div>
                    `;
                } else {
                    div.innerHTML = `
                        <div>
                            <strong>${result.test_name || result.filename}</strong>
                            <span style="color:#ff4d4f; margin-left:10px;">❌ 处理失败</span>
                            <p style="color:#ff4d4f; margin-top:5px; margin-bottom:0; font-size:14px;">${result.error || '未知错误'}</p>
                        </div>
                    `;
                }
                
                resultsList.appendChild(div);
            });
        }
        
        function startProgressTracking() {
            progressTimer = setInterval(async () => {
                if (currentTaskId) {
                    try {
                        const response = await fetch(`/status/${currentTaskId}`);
                        const data = await response.json();
                        
                        if (response.ok) {
                            updateProgress(data);
                            
                            if (['COMPLETED', 'PARTIAL', 'FAILED'].includes(data.status)) {
                                clearInterval(progressTimer);
                                showResults(data);
                                if (data.status === 'FAILED') alert(data.error || '分析失败');
                            }
                        }
                    } catch (error) {
                        console.error('获取进度失败:', error);
                    }
                }
            }, 1000);
        }
        
        function updateProgress(data) {
            const statusMap = {
                'PENDING': '准备中',
                'PROCESSING': '处理中',
                'COMPLETED': '已完成',
                'PARTIAL': '部分文件失败',
                'FAILED': '失败'
            };
            
            document.getElementById('statusText').textContent = statusMap[data.status] || data.status;
            document.getElementById('progressText').textContent = data.progress + '%';
            document.getElementById('fileText').textContent = `${data.current_file}/${data.total_files}`;
            document.getElementById('progressFill').style.width = data.progress + '%';
            
            const remaining = data.total_files - data.current_file;
            document.getElementById('timeText').textContent = remaining > 0 ? `${remaining}个文件` : '即将完成';
            
            // 更新处理步骤信息
            updateProcessingSteps(data);
        }
        
        function updateProcessingSteps(data) {
            const steps = document.getElementById('processingSteps');
            
            if (data.status === 'PENDING') {
                steps.innerHTML = '<p>⏳ 任务已提交，等待处理...</p>';
            } else if (data.status === 'PROCESSING') {
                const currentFile = data.current_file <= data.total_files ? data.current_file : data.total_files;
                const fileName = data.results && data.results.length > 0 ? 
                    data.results[data.results.length - 1].filename || `文件${currentFile}` : 
                    `文件${currentFile}`;
                
                steps.innerHTML = `
                    <p>[REFRESH] 正在处理第 ${currentFile} 个文件</p>
                    <p>📄 当前文件: ${fileName}</p>
                    <p>[AI] 执行AI分析算法...</p>
                    <p>📊 生成专业医疗报告...</p>
                `;
            } else if (['COMPLETED', 'PARTIAL'].includes(data.status)) {
                const successCount = data.results ? data.results.filter(r => r.status === 'SUCCESS').length : 0;
                const failedCount = data.results ? data.results.filter(r => r.status === 'FAILED').length : 0;
                
                steps.innerHTML = `
                    <p>[OK] 所有文件处理完成！</p>
                    <p>📊 成功分析: ${successCount} 个文件</p>
                    ${failedCount > 0 ? `<p>❌ 处理失败: ${failedCount} 个文件</p>` : ''}
                    <p>📋 专业医疗报告已生成</p>
                `;
            } else if (data.status === 'FAILED') {
                steps.innerHTML = `
                    <p>❌ 处理失败</p>
                    <p>[WARN] 请检查文件格式和数据</p>
                    <p>[REFRESH] 建议重新生成演示数据测试</p>
                `;
            }
        }
        
        async function generateDemo() {
            try {
                const count = parseInt(prompt('生成演示文件数量 (1-10):', '3'));
                if (!count || count < 1 || count > 10) return;
                
                const response = await fetch('/demo');
                const data = await response.json();
                
                if (data.status === 'success') {
                    selectedFiles = [];
                    
                    for (let i = 1; i <= count; i++) {
                        const blob = new Blob([data.csv_content], { type: 'text/csv' });
                        const file = new File([blob], `demo_${i}.csv`, { type: 'text/csv' });
                        selectedFiles.push(file);
                    }
                    
                    updateFileList();
                    alert(`[OK] 已生成 ${count} 个演示文件！`);
                } else {
                    alert('❌ 生成失败: ' + data.message);
                }
            } catch (error) {
                alert('❌ 生成失败: ' + error.message);
            }
        }
        
        function resetAll() {
            document.getElementById('uploadForm').reset();
            selectedFiles = [];
            updateFileList();
            document.getElementById('progressSection').style.display = 'none';
            document.getElementById('resultsSection').style.display = 'none';
            if (progressTimer) clearInterval(progressTimer);
            currentTaskId = null;
        }
    </script>
</body>
</html>
    """

@app.post("/upload")
async def upload_files(
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(default=[]),
    patient_name: str = Form(...),
    patient_age: int = Form(...),
    patient_gender: str = Form(...),
    patient_height: str = Form(None),
    patient_weight: str = Form(None),
    test_type: str = Form("COMPREHENSIVE"),
    missing_steps: str = Form("[]"),
):
    """提交压力数据文件并返回任务 ID。"""
    file_data = []
    for file in files:
        filename = file.filename or ""
        if not filename.lower().endswith(".csv"):
            file_data.append({"filename": filename, "error": "仅支持 CSV 文件"})
            continue
        try:
            content = (await file.read()).decode("utf-8-sig")
        except UnicodeDecodeError:
            file_data.append({"filename": filename, "error": "CSV 文件须使用 UTF-8 编码"})
        else:
            file_data.append({"filename": filename, "content": content})
    try:
        missing_names = json.loads(missing_steps)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="missing_steps 须为 JSON 步骤名称列表") from exc
    if not isinstance(missing_names, list) or not all(isinstance(name, str) and name.strip() for name in missing_names):
        raise HTTPException(status_code=422, detail="missing_steps 须为步骤名称列表")
    file_data.extend({"filename": name, "error": "缺少检测文件"} for name in missing_names)
    if not file_data:
        raise HTTPException(status_code=400, detail="没有上传文件")

    patient_info = {
        "name": patient_name, "age": patient_age, "gender": patient_gender,
        "height": patient_height, "weight": patient_weight,
    }
    task = UploadTask(str(uuid.uuid4()), file_data, patient_info, test_type)
    tasks[task.task_id] = task
    background_tasks.add_task(process_files, task)
    return {
        "status": "success", "task_id": task.task_id, "total_files": task.total_files,
        "analysis_mode": "专业分析",
    }


@app.get("/status/{task_id}")
async def get_status(task_id: str):
    task = tasks.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task.status_response()


@app.get("/demo")
async def generate_demo():
    """生成演示数据"""
    try:
        lines = ["time,max_pressure,timestamp,contact_area,total_pressure,data"]
        
        for i in range(100):
            time_val = i * 0.1
            timestamp = f"2025-01-24 12:{(i//10)%60:02d}:{(i*10)%60:02d}"
            pressure = 50 + 30 * abs(math.sin(i * 0.1))
            max_pressure = int(pressure + 10 * (i % 5))
            contact_area = int(40 + 15 * abs(math.cos(i * 0.05)))
            total_pressure = max_pressure * contact_area
            
            matrix = []
            for r in range(32):
                for c in range(32):
                    dist = ((r - 16) ** 2 + (c - 16) ** 2) ** 0.5
                    val = max(0, int(pressure * (1 - dist / 20)))
                    if dist < 8:
                        val += (i + r + c) % 10
                    matrix.append(val)
            
            data_str = json.dumps(matrix)
            lines.append(f"{time_val},{max_pressure},{timestamp},{contact_area},{total_pressure},{data_str}")
        
        return {
            "status": "success",
            "csv_content": "\n".join(lines)
        }
        
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/api/analysis/analyze")
async def analyze_data(request_data: dict):
    """兼容单文件 JSON 接口，共用批量上传的任务和结果。"""
    csv_data = request_data.get("csv_data")
    patient_info = request_data.get("patient_info", {})
    if not isinstance(csv_data, str) or not csv_data.strip():
        raise HTTPException(status_code=400, detail="缺少 csv_data")
    if not isinstance(patient_info, dict):
        raise HTTPException(status_code=422, detail="patient_info 须为对象")
    files = [{"filename": f"{patient_info.get('name', 'unknown')}_data.csv", "content": csv_data}]
    task = UploadTask(str(uuid.uuid4()), files, patient_info, request_data.get("test_type", "COMPREHENSIVE"))
    tasks[task.task_id] = task
    await process_files(task)
    if task.status == "FAILED":
        return {"status": "error", "task_id": task.task_id, "message": task.error, "results": task.results}
    return {
        "status": "success", "task_id": task.task_id,
        "data": {**task.summary, "analysis_summary": task.summary, "detailed_results": task.results,
                 "report_url": task.comprehensive_report_url},
    }


@app.get("/api/analysis/results/{analysis_id}")
async def get_analysis_results(analysis_id: str):
    task = tasks.get(analysis_id)
    if task is None:
        task = next((item for item in tasks.values() if item.comprehensive_report_id == analysis_id), None)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    response = task.status_response()
    if task.status in ("COMPLETED", "PARTIAL"):
        response.update({
            "status": "success", "task_status": task.status, "analysis_id": analysis_id,
            "report_url": task.comprehensive_report_url, "analysis_summary": task.summary,
            "created_at": task.start_time.isoformat(), "completed_at": task.end_time.isoformat(),
        })
    return response


@app.get("/health")
async def health():
    """健康检查"""
    return {"status": "healthy", "timestamp": datetime.now().isoformat()}

if __name__ == "__main__":
    PORT = 8000  # 使用8000端口兼容主程序
    print("[START] 启动 SarcNeuro Edge 独立分析服务...")
    print(f"[URL] 访问地址: http://localhost:{PORT}")
    print("[FEATURE] 功能：JSON API分析 | 文件上传 | 实时进度 | 批量处理")
    
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
