"""真实 ASGI 接口与两种传感器尺寸的回归测试，所有报告写入临时目录。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from core.analyzer import SarcNeuroAnalyzer


def pressure_csv(columns, positions):
    lines = ["time,max_pressure,timestamp,contact_area,total_pressure,data"]
    for t, (x, y) in enumerate(positions):
        matrix = [0] * (columns * 32)
        matrix[y * columns + x] = 9
        lines.append(f'{t},9,2025-01-01,1,9,"{json.dumps(matrix)}"')
    return "\n".join(lines)


class PressureGeometryTests(unittest.TestCase):
    def test_keeps_full_row_major_matrix_and_coordinates(self):
        analyzer = SarcNeuroAnalyzer()
        for columns in (32, 64, 96):
            with self.subTest(columns=columns):
                positions = [(columns - 2, 3), (2, 31)]
                points = analyzer.parse_csv_data(pressure_csv(columns, positions))
                self.assertEqual(len(points[-1].data), 32 * columns)
                self.assertEqual(analyzer._calculate_cop_trajectory(points), positions)
                self.assertEqual(analyzer._separate_feet_data(points), (points[:1], points[1:]))
                self.assertEqual(analyzer._separate_feet_data(points[1:]), ([], points[1:]))

    def test_historical_short_frame_keeps_its_original_grid(self):
        analyzer = SarcNeuroAnalyzer()
        points = analyzer.parse_csv_data('time,max_pressure,timestamp,contact_area,total_pressure,data\n0,2,t,1,2,[0,2]')
        self.assertEqual(len(points[0].data), 1024)
        self.assertEqual(points[0].center_of_pressure(), (1.0, 0.0))


class AnalysisApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        with patch.dict(os.environ, {"SARCNEURO_DATA_DIR": self.directory.name}):
            import standalone_upload
        self.edge = standalone_upload
        self.output = Path(self.directory.name) / "reports"
        self.output.mkdir(exist_ok=True)
        self.enterContext(patch.object(self.edge, "reports_dir", self.output))
        self.enterContext(patch.object(self.edge, "tasks", {}))
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.edge.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.csv = pressure_csv(64, [(1, 2), (62, 30), (4, 4)])
        self.patient = {"name": "示例甲", "age": 70, "gender": "FEMALE", "height": "None"}

    async def upload(self, files, missing_steps=()):
        form = {f"patient_{k}": v for k, v in self.patient.items()}
        form["missing_steps"] = json.dumps(missing_steps)
        reply = await self.client.post(
            "/upload", data=form,
            files=[("files", (name, value, "text/csv")) for name, value in files],
        )
        reply.raise_for_status()
        status = await self.client.get(f"/status/{reply.json()['task_id']}")
        status.raise_for_status()
        return status.json()

    def report(self, status):
        return (self.output / Path(status["comprehensive_report_url"]).name).read_text(encoding="utf-8")

    async def test_actual_summary_in_status_detail_and_report(self):
        status = await self.upload([("walk.CSV", self.csv)])
        self.assertEqual(status["status"], "COMPLETED", status)
        actual = status["results"][0]["analysis_summary"]
        detail = (await self.client.get(f"/api/analysis/results/{status['comprehensive_report_id']}")).json()
        for key, value in actual.items():
            self.assertEqual(status[key], value)
            self.assertEqual(detail[key], value)
        html = self.report(status)
        from enhanced_report_template import RISK_LABELS
        self.assertIn(f'综合评分 {actual["overall_score"]:.1f} / 100', html)
        self.assertIn(f'风险等级 {RISK_LABELS[actual["risk_level"]]}', html)
        self.assertNotIn("2025/06/12", html)
        self.assertNotIn("17.321553", html)
        self.assertNotIn("综合评估显示高风险", html)

    async def test_partial_and_all_failed(self):
        mixed = await self.upload([("walk.csv", self.csv), ("bad.csv", "empty")], missing_steps=["第3步"])
        self.assertEqual(mixed["status"], "PARTIAL", mixed)
        self.assertEqual([r["status"] for r in mixed["results"]], ["SUCCESS", "FAILED", "FAILED"])
        self.assertEqual(mixed["overall_score"], mixed["results"][0]["analysis_summary"]["overall_score"])
        self.assertIn("bad.csv", self.report(mixed))
        self.assertIn("第3步（缺少检测文件）", self.report(mixed))
        failed = await self.upload([("one.csv", "empty"), ("two.csv", "empty")])
        self.assertEqual(failed["status"], "FAILED", failed)
        self.assertTrue(failed["error"])
        self.assertNotIn("overall_score", failed)
        self.assertIsNone(failed["comprehensive_report_url"])

    async def test_multifile_risk_uses_highest_and_scores_use_mean(self):
        low = pressure_csv(32, [(1, 1)] * 3)
        high = pressure_csv(64, [(62, 30), (0, 0)] * 20)
        status = await self.upload([("low.csv", low), ("high.csv", high)])
        self.assertEqual(status["status"], "COMPLETED", status)
        low, high = [r["analysis_summary"] for r in status["results"]]
        self.assertEqual((low["risk_level"], high["risk_level"]), ("LOW", "HIGH"))
        self.assertEqual(status["risk_level"], "HIGH")
        self.assertEqual(status["overall_score"], round((low["overall_score"] + high["overall_score"]) / 2, 1))
        self.assertIn("风险等级 高风险", self.report(status))
        self.patient["age"] = 90
        oldest = await self.upload([("older.csv", pressure_csv(32, [(1, 1)] * 3))])
        self.assertLessEqual(oldest["overall_score"], 100)

    async def test_pending_task_can_be_polled_before_worker_runs(self):
        from fastapi import BackgroundTasks
        with patch.object(BackgroundTasks, "add_task") as enqueue:
            pending = await self.upload([("walk.csv", self.csv)])
        self.assertEqual(pending["status"], "PENDING")
        self.assertNotIn("overall_score", pending)
        enqueue.assert_called_once()

    async def test_report_storage_failure(self):
        with patch.object(self.edge, "save_report", side_effect=OSError("write failed")):
            failed = await self.upload([("walk.csv", self.csv)])
        self.assertEqual(failed["status"], "FAILED")
        self.assertIsNone(failed["comprehensive_report_url"])
        self.assertNotIn("risk_level", failed)

    async def test_legacy_json_and_missing_task(self):
        result = await self.client.post("/api/analysis/analyze", json={
            "csv_data": self.csv, "patient_info": self.patient,
        })
        payload = result.json()
        self.assertEqual(payload["status"], "success", payload)
        for key, value in payload["data"]["detailed_results"][0]["analysis_summary"].items():
            self.assertEqual(payload["data"][key], value)
        invalid = await self.client.post("/api/analysis/analyze", json={
            "csv_data": "empty", "patient_info": self.patient,
        })
        self.assertEqual(invalid.json()["status"], "error")
        self.assertEqual((await self.client.get("/api/analysis/results/does-not-exist")).status_code, 404)


if __name__ == "__main__":
    unittest.main()
