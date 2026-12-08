"""Desktop report upload, polling and local storage. Called on a worker thread."""

from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
import json
import re
import tempfile
import time
import uuid


def run_analysis(service, paths, patient, cancel, progress, missing_steps=()):
    import requests

    def check_cancelled():
        if cancel.is_set():
            raise InterruptedError("已停止等待分析")

    check_cancelled()
    progress("正在连接分析服务", 0)
    if not service.is_running and not service.start_service():
        raise RuntimeError("无法启动本地分析服务")
    check_cancelled()
    fields = {
        "patient_name": patient["name"],
        "patient_age": patient["age"],
        "patient_gender": {"男": "MALE", "女": "FEMALE"}.get(patient["gender"], patient["gender"]),
        "test_type": patient.get("test_type", "COMPREHENSIVE"),
    }
    for key in ("height", "weight"):
        if patient.get(key) not in (None, ""):
            fields[f"patient_{key}"] = patient[key]
    if missing_steps:
        fields["missing_steps"] = json.dumps(list(missing_steps), ensure_ascii=False)

    progress("正在上传检测文件", 5)
    with requests.Session() as http:
        http.trust_env = False  # 本机患者数据直接通过回环接口传输。
        with ExitStack() as stack:
            files = []
            for path in map(Path, paths):
                check_cancelled()
                stream = stack.enter_context(path.open("rb"))
                files.append(("files", (path.name, stream, "text/csv")))
            response = http.post(f"{service.base_url}/upload", files=files, data=fields,
                                 timeout=(5, 60))
            response.raise_for_status()
            task_id = response.json()["task_id"]

        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            check_cancelled()
            try:
                response = http.get(f"{service.base_url}/status/{task_id}", timeout=(3, 8))
            except (requests.Timeout, requests.ConnectionError):
                progress("服务暂未响应，正在等待", None)
            else:
                response.raise_for_status()
                result = response.json()
                status = result["status"]
                if status == "FAILED":
                    errors = [result.get("error") or "检测文件分析失败"]
                    errors.extend(f"{item['filename']}（{item['error']}）" for item in result.get("results", [])
                                  if item.get("error"))
                    raise ValueError("\n".join(errors))
                if status in ("COMPLETED", "PARTIAL"):
                    break
                progress("正在分析检测文件", 10 + 0.8 * result.get("progress", 0))
            cancel.wait(0.5)
        else:
            raise TimeoutError("等待分析结果超时")

        check_cancelled()
        report_url = result.get("comprehensive_report_url")
        if not report_url:
            raise ValueError("分析服务没有生成报告")
        progress("正在保存报告", 95)
        response = http.get(f"{service.base_url}{report_url}", timeout=(5, 30))
        response.raise_for_status()
        check_cancelled()
        report = save_html_report(response.content, patient)
    return result, report


def save_html_report(content, patient):
    base = Path.cwd()
    now = datetime.now()
    directory = base / "tmp" / now.strftime("%Y-%m-%d") / "reports"
    directory.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", patient["name"]).strip(". ")[:64] or "患者"
    filename = f"{name}-综合报告-{now:%H%M%S}-{uuid.uuid4().hex}.html"
    destination = directory / filename
    stream = tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return str(destination)
