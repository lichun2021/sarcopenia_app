#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 下肢功能足底压力评估系统独立 SQLite 数据库层（lower_limb_assessment.db）。

独立于旧版 sarcopenia_system.db，支持：
  - 单张大垫配置与方向旋转角度持久化
  - 患者基础档案（分页搜索 + 最近评估分数/次数/报告状态）
  - 评估会话（含 visit_number 复评次序、静立称重基线 F_base、7维度100分与结构化指标）
  - 动作多试次（action_trials：支持单遍结束、跳过、重测、急停保留）
  - PDF 报告索引（支持按不同个人对比基准：默认上次 / T0 / 任意历史次生成多份报告）
"""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from assessment_protocol import PROTOCOL_VERSION, build_session_trial_plan
from mat_profile import DEFAULT_MAT_PROFILE


DEFAULT_DB_PATH = "lower_limb_assessment.db"


def _json_dumps(value: Any) -> Optional[str]:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_loads(raw: Optional[str], default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


class AssessmentDatabase:
    """下肢功能足底压力评估 V2.0 SQLite 数据库管理类。"""

    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = str(db_path)
        self.init_database()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 8000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def init_database(self):
        with closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS mat_configs (
                    config_id TEXT PRIMARY KEY,
                    spec_id TEXT NOT NULL,
                    port TEXT,
                    rotation_deg INTEGER NOT NULL DEFAULT 0,
                    is_simulated INTEGER NOT NULL DEFAULT 0,
                    updated_time TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS patients (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    gender TEXT NOT NULL CHECK (gender IN ('男', '女')),
                    age INTEGER NOT NULL CHECK (age > 0 AND age <= 120),
                    height_cm REAL CHECK (height_cm IS NULL OR (height_cm >= 50 AND height_cm <= 250)),
                    weight_kg REAL CHECK (weight_kg IS NULL OR (weight_kg >= 10 AND weight_kg <= 300)),
                    phone TEXT,
                    notes TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_time TEXT NOT NULL,
                    updated_time TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS assessment_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patient_id INTEGER NOT NULL,
                    session_code TEXT NOT NULL,
                    session_name TEXT NOT NULL,
                    visit_number INTEGER NOT NULL DEFAULT 1,
                    protocol_version TEXT NOT NULL DEFAULT 'V2.0',
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'in_progress', 'completed', 'interrupted', 'aborted')),
                    baseline_total_load REAL,
                    baseline_assisted INTEGER NOT NULL DEFAULT 0,
                    baseline_meta_json TEXT,
                    mat_spec_id TEXT NOT NULL DEFAULT 'jqgy_yl_295',
                    mat_rotation_deg INTEGER NOT NULL DEFAULT 0,
                    total_score REAL,
                    dimension_scores_json TEXT,
                    body_part_scores_json TEXT,
                    action_metrics_json TEXT,
                    abort_reason TEXT,
                    notes TEXT,
                    created_time TEXT NOT NULL,
                    completed_time TEXT,
                    FOREIGN KEY (patient_id) REFERENCES patients (id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS action_trials (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    trial_order INTEGER NOT NULL,
                    stage_order INTEGER NOT NULL,
                    action_code TEXT NOT NULL,
                    trial_index INTEGER NOT NULL DEFAULT 1,
                    side TEXT NOT NULL DEFAULT 'BOTH',
                    label TEXT NOT NULL,
                    support_mode TEXT NOT NULL DEFAULT 'NONE',
                    facing TEXT NOT NULL DEFAULT 'FACING_AWAY_CHAIR',
                    is_optional INTEGER NOT NULL DEFAULT 0,
                    rest_after_sec INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'in_progress', 'completed', 'skipped', 'aborted')),
                    data_file_path TEXT,
                    frame_count INTEGER DEFAULT 0,
                    duration_sec REAL DEFAULT 0.0,
                    sample_rate_hz REAL DEFAULT 45.0,
                    trial_metrics_json TEXT,
                    start_time TEXT,
                    end_time TEXT,
                    notes TEXT,
                    FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS session_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    compared_session_id INTEGER,
                    compared_label TEXT NOT NULL,
                    pdf_path TEXT NOT NULL,
                    html_path TEXT,
                    summary_json TEXT,
                    created_time TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER,
                    detail TEXT,
                    created_time TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_patients_order ON patients(is_active, updated_time DESC, id DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_patient ON assessment_sessions(patient_id, created_time DESC, id DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_date ON assessment_sessions(created_time DESC, id DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trials_session ON action_trials(session_id, trial_order)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_session ON session_reports(session_id, created_time DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_logs(created_time DESC, id DESC)")

    # ==================== 临床操作审计与在线安全备份 ====================
    def _insert_audit(self, conn: sqlite3.Connection, action: str, entity_type: str,
                      entity_id: Optional[int] = None, detail: Optional[str] = None) -> None:
        conn.execute(
            "INSERT INTO audit_logs (action, entity_type, entity_id, detail, created_time) VALUES (?, ?, ?, ?, ?)",
            (str(action), str(entity_type), entity_id, detail, datetime.now().isoformat()),
        )

    def record_audit(self, action: str, entity_type: str,
                     entity_id: Optional[int] = None, detail: Optional[str] = None) -> None:
        with closing(self._connect()) as conn, conn:
            self._insert_audit(conn, action, entity_type, entity_id, detail)

    def get_recent_audit_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def backup_database(self, dest_path: str | Path) -> Path:
        """使用 SQLite 原生 Online Backup API 执行 WAL 一致性热备份。"""
        target = Path(dest_path).resolve()
        source_resolved = Path(self.db_path).resolve()
        if target == source_resolved:
            raise ValueError("备份目标路径不能与当前数据库路径相同")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_target = target.with_name(f"{target.name}.part")
        temp_target.unlink(missing_ok=True)
        try:
            with closing(self._connect()) as src_conn:
                with closing(sqlite3.connect(str(temp_target), timeout=10.0)) as dst_conn:
                    src_conn.backup(dst_conn)
            temp_target.replace(target)
        except Exception:
            temp_target.unlink(missing_ok=True)
            raise
        self.record_audit("db_backup", "database", None, f"backup -> {target.name}")
        return target

    # ==================== 单张传感垫配置 ====================
    def save_mat_config(self, port: Optional[str], rotation_deg: int = DEFAULT_MAT_PROFILE.default_rotation_deg,
                        spec_id: str = DEFAULT_MAT_PROFILE.spec_id,
                        is_simulated: bool = False) -> bool:
        now = datetime.now().isoformat()
        norm_rot = 180 if (int(rotation_deg) % 360) == 180 else 0
        with closing(self._connect()) as conn, conn:
            conn.execute("""
                INSERT INTO mat_configs (config_id, spec_id, port, rotation_deg, is_simulated, updated_time)
                VALUES ('primary_mat', ?, ?, ?, ?, ?)
                ON CONFLICT(config_id) DO UPDATE SET
                    spec_id = excluded.spec_id,
                    port = excluded.port,
                    rotation_deg = excluded.rotation_deg,
                    is_simulated = excluded.is_simulated,
                    updated_time = excluded.updated_time
            """, (spec_id, port, norm_rot, int(bool(is_simulated)), now))
        return True

    def get_mat_config(self) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM mat_configs WHERE config_id = 'primary_mat'").fetchone()
            if not row:
                return None
            data = dict(row)
            data["is_simulated"] = bool(data["is_simulated"])
            data["rotation_deg"] = 180 if (int(data.get("rotation_deg", 0)) % 360) == 180 else 0
            return data

    # ==================== 患者档案管理 ====================
    def _normalize_patient_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        # 同时兼容 height/height_cm 与 weight/weight_kg 字段读取，方便 UI 复用
        out = dict(row)
        out["height"] = out.get("height_cm")
        out["weight"] = out.get("weight_kg")
        return out

    def add_patient(self, name: str, gender: str, age: int,
                    height: Optional[float] = None, weight: Optional[float] = None,
                    phone: Optional[str] = None, notes: Optional[str] = None) -> int:
        now = datetime.now().isoformat()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("""
                INSERT INTO patients (name, gender, age, height_cm, weight_kg, phone, notes, created_time, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (name.strip(), gender, int(age), height, weight, phone, notes, now, now))
            pid = int(cur.lastrowid)
            self._insert_audit(conn, "patient_create", "patient", pid, f"gender={gender},age={int(age)}")
            return pid

    def update_patient(self, patient_id: int, **kwargs) -> bool:
        field_map = {
            "name": "name",
            "gender": "gender",
            "age": "age",
            "height": "height_cm",
            "height_cm": "height_cm",
            "weight": "weight_kg",
            "weight_kg": "weight_kg",
            "phone": "phone",
            "notes": "notes",
        }
        sets: List[str] = []
        values: List[Any] = []
        for k, v in kwargs.items():
            if k in field_map:
                sets.append(f"{field_map[k]} = ?")
                values.append(v)
        if not sets:
            return False
        sets.append("updated_time = ?")
        values.append(datetime.now().isoformat())
        values.append(patient_id)
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(f"UPDATE patients SET {', '.join(sets)} WHERE id = ? AND is_active = 1", values)
            if cur.rowcount > 0:
                updated_fields = ",".join(sorted(k for k in kwargs if k in field_map))
                self._insert_audit(conn, "patient_update", "patient", patient_id, f"fields={updated_fields}")
            return cur.rowcount > 0

    def delete_patient(self, patient_id: int) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("UPDATE patients SET is_active = 0, updated_time = ? WHERE id = ?",
                               (datetime.now().isoformat(), patient_id))
            if cur.rowcount > 0:
                self._insert_audit(conn, "patient_delete", "patient", patient_id, "soft_delete")
            return cur.rowcount > 0

    def get_patient_by_id(self, patient_id: int) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM patients WHERE id = ? AND is_active = 1", (patient_id,)).fetchone()
            return self._normalize_patient_row(dict(row)) if row else None

    def get_all_patients(self) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM patients WHERE is_active = 1 ORDER BY updated_time DESC, id DESC").fetchall()
            return [self._normalize_patient_row(dict(r)) for r in rows]

    def get_patient_page(self, keyword: str = "", page: int = 1, page_size: int = 50) -> Tuple[List[Dict[str, Any]], int, int]:
        where = "p.is_active = 1"
        params: Tuple[Any, ...] = ()
        if keyword and keyword.strip():
            kw = f"%{keyword.strip()}%"
            where += " AND (p.name LIKE ? OR p.phone LIKE ? OR p.notes LIKE ?)"
            params = (kw, kw, kw)
        with closing(self._connect()) as conn:
            total = conn.execute(f"SELECT count(*) FROM patients p WHERE {where}", params).fetchone()[0]
            max_page = max(1, (total + page_size - 1) // page_size)
            page = max(1, min(page, max_page))
            rows = conn.execute(f"""
                SELECT p.*,
                       s.id AS latest_session_id,
                       s.status AS latest_status,
                       s.total_score AS latest_score,
                       s.visit_number AS latest_visit_number,
                       (SELECT count(*) FROM assessment_sessions cs
                        WHERE cs.patient_id = p.id AND cs.status IN ('completed', 'aborted')) AS completed_visits,
                       EXISTS (SELECT 1 FROM session_reports r
                               JOIN assessment_sessions rs ON rs.id = r.session_id
                               WHERE rs.patient_id = p.id) AS has_report
                FROM patients p
                LEFT JOIN assessment_sessions s ON s.id = (
                    SELECT id FROM assessment_sessions
                    WHERE patient_id = p.id
                    ORDER BY created_time DESC, id DESC LIMIT 1
                )
                WHERE {where}
                ORDER BY p.updated_time DESC, p.id DESC
                LIMIT ? OFFSET ?
            """, (*params, page_size, (page - 1) * page_size)).fetchall()
            return [self._normalize_patient_row(dict(r)) for r in rows], total, page

    # ==================== 评估会话与试次管理 ====================
    def create_assessment_session(
        self,
        patient_id: int,
        session_name: Optional[str] = None,
        mat_spec_id: str = DEFAULT_MAT_PROFILE.spec_id,
        mat_rotation_deg: int = DEFAULT_MAT_PROFILE.default_rotation_deg,
    ) -> int:
        now = datetime.now()
        now_iso = now.isoformat()
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(visit_number), 0) AS max_visit FROM assessment_sessions WHERE patient_id = ?",
                (patient_id,),
            ).fetchone()
            visit_number = int(row["max_visit"]) + 1
            code = f"AS-{now:%Y%m%d%H%M%S}-{patient_id}"
            name = session_name or f"第{visit_number}次评估 ({now:%Y-%m-%d %H:%M})"
            cur = conn.execute("""
                INSERT INTO assessment_sessions (
                    patient_id, session_code, session_name, visit_number,
                    protocol_version, status, mat_spec_id, mat_rotation_deg, created_time
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """, (patient_id, code, name, visit_number, PROTOCOL_VERSION, mat_spec_id, int(mat_rotation_deg) % 360, now_iso))
            session_id = int(cur.lastrowid)

            for bp in build_session_trial_plan():
                conn.execute("""
                    INSERT INTO action_trials (
                        session_id, trial_order, stage_order, action_code, trial_index,
                        side, label, support_mode, facing, is_optional, rest_after_sec, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'NONE', ?, ?, ?, 'pending')
                """, (
                    session_id, bp.trial_order, bp.stage_order, bp.action_code, bp.trial_index,
                    bp.side, bp.label, bp.facing, int(bp.is_optional), bp.rest_after_sec,
                ))
            conn.execute("UPDATE patients SET updated_time = ? WHERE id = ?", (now_iso, patient_id))
            self._insert_audit(conn, "session_create", "session", session_id, f"patient_id={patient_id},visit={visit_number}")
            return session_id

    def _hydrate_session(self, row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        d = dict(row)
        d["baseline_assisted"] = bool(d.get("baseline_assisted"))
        d["baseline_meta"] = _json_loads(d.get("baseline_meta_json"), {})
        d["dimension_scores"] = _json_loads(d.get("dimension_scores_json"), {})
        d["body_part_scores"] = _json_loads(d.get("body_part_scores_json"), {})
        d["action_metrics"] = _json_loads(d.get("action_metrics_json"), {})
        return d

    def _hydrate_trial(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["is_optional"] = bool(d.get("is_optional"))
        d["trial_metrics"] = _json_loads(d.get("trial_metrics_json"), {})
        return d

    def get_session_by_id(self, session_id: int) -> Optional[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM assessment_sessions WHERE id = ?", (session_id,)).fetchone()
            return self._hydrate_session(row)

    def get_session_trials(self, session_id: int) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM action_trials WHERE session_id = ? ORDER BY trial_order ASC",
                (session_id,),
            ).fetchall()
            return [self._hydrate_trial(r) for r in rows]

    def get_patient_sessions(self, patient_id: int) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM assessment_sessions WHERE patient_id = ? ORDER BY created_time DESC, id DESC",
                (patient_id,),
            ).fetchall()
            return [self._hydrate_session(r) for r in rows]

    def get_patient_completed_sessions(self, patient_id: int, ascending: bool = False) -> List[Dict[str, Any]]:
        """返回患者所有已结束且含有效评估数据的会话（completed / aborted 且静立基线已完成）。"""
        order = "ASC" if ascending else "DESC"
        with closing(self._connect()) as conn:
            rows = conn.execute(f"""
                SELECT * FROM assessment_sessions
                WHERE patient_id = ?
                  AND status IN ('completed', 'aborted')
                ORDER BY created_time {order}, id {order}
            """, (patient_id,)).fetchall()
            return [self._hydrate_session(r) for r in rows]

    def get_comparable_history_sessions(self, patient_id: int, target_session_id: int) -> List[Dict[str, Any]]:
        """
        返回可供某次评估对比的历史有效会话（时间早于目标会话，按新到旧排列）。
        列表第 0 项即“上一次评估”（默认对比基准），最后 1 项即“首次评估 T0”。
        """
        target = self.get_session_by_id(target_session_id)
        if not target:
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT * FROM assessment_sessions
                WHERE patient_id = ?
                  AND id != ?
                  AND status IN ('completed', 'aborted')
                  AND (created_time < ? OR (created_time = ? AND id < ?))
                ORDER BY created_time DESC, id DESC
            """, (patient_id, target_session_id, target["created_time"], target["created_time"], target_session_id)).fetchall()
            return [self._hydrate_session(r) for r in rows]

    def get_sessions_on_date(self, day: date) -> List[Dict[str, Any]]:
        start = day.isoformat()
        end = (day + timedelta(days=1)).isoformat()
        with closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT s.*, p.name AS patient_name, p.gender AS patient_gender, p.age AS patient_age
                FROM assessment_sessions s
                JOIN patients p ON p.id = s.patient_id
                WHERE p.is_active = 1 AND s.created_time >= ? AND s.created_time < ?
                ORDER BY s.created_time DESC, s.id DESC
            """, (start, end)).fetchall()
            return [self._hydrate_session(r) for r in rows]

    def update_trial(
        self,
        trial_id: int,
        status: str,
        support_mode: Optional[str] = None,
        facing: Optional[str] = None,
        data_file_path: Optional[str] = None,
        frame_count: Optional[int] = None,
        duration_sec: Optional[float] = None,
        sample_rate_hz: Optional[float] = None,
        trial_metrics: Optional[Dict[str, Any]] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> bool:
        sets = ["status = ?"]
        vals: List[Any] = [status]
        optional_fields = [
            ("support_mode", support_mode),
            ("facing", facing),
            ("data_file_path", data_file_path),
            ("frame_count", frame_count),
            ("duration_sec", duration_sec),
            ("sample_rate_hz", sample_rate_hz),
            ("trial_metrics_json", _json_dumps(trial_metrics) if trial_metrics is not None else None),
            ("start_time", start_time),
            ("end_time", end_time),
            ("notes", notes),
        ]
        for col, val in optional_fields:
            if val is not None:
                sets.append(f"{col} = ?")
                vals.append(val)
        if status == "pending":
            sets.extend([
                "data_file_path = NULL",
                "frame_count = 0",
                "duration_sec = 0.0",
                "trial_metrics_json = NULL",
                "start_time = NULL",
                "end_time = NULL",
            ])
        vals.append(trial_id)
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(f"UPDATE action_trials SET {', '.join(sets)} WHERE id = ?", vals)
            if cur.rowcount > 0 and status in ("in_progress", "completed", "skipped"):
                conn.execute("""
                    UPDATE assessment_sessions
                    SET status = 'in_progress'
                    WHERE id = (SELECT session_id FROM action_trials WHERE id = ?)
                      AND status = 'pending'
                """, (trial_id,))
            return cur.rowcount > 0

    def update_session_baseline(
        self,
        session_id: int,
        baseline_total_load: float,
        baseline_assisted: bool = False,
        baseline_meta: Optional[Dict[str, Any]] = None,
    ) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("""
                UPDATE assessment_sessions
                SET baseline_total_load = ?, baseline_assisted = ?, baseline_meta_json = ?
                WHERE id = ?
            """, (float(baseline_total_load), int(bool(baseline_assisted)), _json_dumps(baseline_meta or {}), session_id))
            return cur.rowcount > 0

    def update_session_rotation(self, session_id: int, rotation_deg: int) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "UPDATE assessment_sessions SET mat_rotation_deg = ? WHERE id = ?",
                (int(rotation_deg) % 360, session_id),
            )
            return cur.rowcount > 0

    def update_session_status(self, session_id: int, status: str, abort_reason: Optional[str] = None) -> bool:
        now = datetime.now().isoformat()
        completed_time = now if status in ("completed", "aborted") else None
        with closing(self._connect()) as conn, conn:
            if completed_time:
                cur = conn.execute("""
                    UPDATE assessment_sessions
                    SET status = ?, abort_reason = COALESCE(?, abort_reason), completed_time = COALESCE(completed_time, ?)
                    WHERE id = ?
                """, (status, abort_reason, completed_time, session_id))
            else:
                cur = conn.execute("""
                    UPDATE assessment_sessions
                    SET status = ?, abort_reason = COALESCE(?, abort_reason)
                    WHERE id = ?
                """, (status, abort_reason, session_id))
            return cur.rowcount > 0

    def save_session_analysis(
        self,
        session_id: int,
        total_score: float,
        dimension_scores: Dict[str, Any],
        body_part_scores: Dict[str, Any],
        action_metrics: Dict[str, Any],
        baseline_total_load: Optional[float] = None,
    ) -> bool:
        with closing(self._connect()) as conn, conn:
            if baseline_total_load is not None:
                cur = conn.execute("""
                    UPDATE assessment_sessions
                    SET total_score = ?, dimension_scores_json = ?, body_part_scores_json = ?,
                        action_metrics_json = ?, baseline_total_load = ?
                    WHERE id = ?
                """, (
                    round(float(total_score), 2),
                    _json_dumps(dimension_scores),
                    _json_dumps(body_part_scores),
                    _json_dumps(action_metrics),
                    float(baseline_total_load),
                    session_id,
                ))
            else:
                cur = conn.execute("""
                    UPDATE assessment_sessions
                    SET total_score = ?, dimension_scores_json = ?, body_part_scores_json = ?,
                        action_metrics_json = ?
                    WHERE id = ?
                """, (
                    round(float(total_score), 2),
                    _json_dumps(dimension_scores),
                    _json_dumps(body_part_scores),
                    _json_dumps(action_metrics),
                    session_id,
                ))
            return cur.rowcount > 0

    def delete_session(self, session_id: int) -> bool:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM assessment_sessions WHERE id = ?", (session_id,))
            if cur.rowcount > 0:
                self._insert_audit(conn, "session_delete", "session", session_id, "hard_delete")
            return cur.rowcount > 0

    # ==================== PDF 报告记录 ====================
    def save_session_report(
        self,
        session_id: int,
        pdf_path: str,
        compared_session_id: Optional[int],
        compared_label: str,
        html_path: Optional[str] = None,
        summary: Optional[Dict[str, Any]] = None,
    ) -> int:
        resolved_pdf = str(Path(pdf_path).resolve())
        resolved_html = str(Path(html_path).resolve()) if html_path else None
        now = datetime.now().isoformat()
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("""
                INSERT INTO session_reports (
                    session_id, compared_session_id, compared_label, pdf_path, html_path, summary_json, created_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (session_id, compared_session_id, compared_label, resolved_pdf, resolved_html, _json_dumps(summary), now))
            rid = int(cur.lastrowid)
            self._insert_audit(conn, "report_generate", "report", rid, f"session_id={session_id},file={Path(resolved_pdf).name}")
            return rid

    def get_session_reports(self, session_id: int) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM session_reports WHERE session_id = ? ORDER BY created_time DESC, id DESC",
                (session_id,),
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["summary"] = _json_loads(d.get("summary_json"), {})
                result.append(d)
            return result

    def get_patient_reports(self, patient_id: int) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT r.*, s.visit_number, s.session_name, s.total_score, s.created_time AS session_time
                FROM session_reports r
                JOIN assessment_sessions s ON s.id = r.session_id
                WHERE s.patient_id = ?
                ORDER BY r.created_time DESC, r.id DESC
            """, (patient_id,)).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["summary"] = _json_loads(d.get("summary_json"), {})
                result.append(d)
            return result


# 默认全局实例（便于模块间直接导入，测试可独立实例化隔离路径）
assessment_db = AssessmentDatabase()
