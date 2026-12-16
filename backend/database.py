from __future__ import annotations

import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PHOTOS_DIR = DATA_DIR / "photos"
PROFILES_PHOTO_DIR = PHOTOS_DIR / "profiles"
CHECKINS_PHOTO_DIR = PHOTOS_DIR / "checkins"
DB_PATH = DATA_DIR / "smartclass.db"


def local_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def local_today_str() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


@contextmanager
def get_db(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    with get_db(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS students (
                student_id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                class_code TEXT NOT NULL,
                is_face_locked INTEGER NOT NULL DEFAULT 0,
                enrolled_at TEXT,
                avatar_rel_path TEXT,
                import_order INTEGER
            );

            CREATE TABLE IF NOT EXISTS face_embeddings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
                pose_label TEXT NOT NULL,
                embedding BLOB NOT NULL,
                dim INTEGER NOT NULL,
                quality_score REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_face_student
                ON face_embeddings(student_id);

            CREATE TABLE IF NOT EXISTS system_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                campus_name TEXT NOT NULL,
                school_ip TEXT NOT NULL,
                allowed_cidr TEXT NOT NULL,
                require_wifi_match INTEGER NOT NULL DEFAULT 1,
                attendance_open INTEGER NOT NULL DEFAULT 1,
                enrollment_open INTEGER NOT NULL DEFAULT 0,
                enroll_token TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS attendance_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checkin_date TEXT NOT NULL,
                student_id TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
                client_ip TEXT NOT NULL,
                liveness_score REAL NOT NULL,
                flash_score REAL NOT NULL,
                similarity_score REAL NOT NULL,
                challenge_log TEXT NOT NULL,
                checked_in_at TEXT NOT NULL,
                checkin_photo_rel_path TEXT,
                UNIQUE(checkin_date, student_id)
            );
            """
        )

        # Tự động nâng cấp cột ảnh & thứ tự import cho DB cũ mà không mất dữ liệu khuôn mặt đã lưu
        st_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(students)").fetchall()
        }
        if "avatar_rel_path" not in st_cols:
            conn.execute("ALTER TABLE students ADD COLUMN avatar_rel_path TEXT")
        if "import_order" not in st_cols:
            conn.execute("ALTER TABLE students ADD COLUMN import_order INTEGER")
        conn.execute(
            "UPDATE students SET import_order = rowid WHERE import_order IS NULL"
        )

        log_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(attendance_logs)").fetchall()
        }
        if "checkin_photo_rel_path" not in log_cols:
            conn.execute(
                "ALTER TABLE attendance_logs ADD COLUMN checkin_photo_rel_path TEXT"
            )

        cfg_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(system_settings)").fetchall()
        }
        if "teacher_pin" not in cfg_cols:
            conn.execute(
                "ALTER TABLE system_settings ADD COLUMN teacher_pin TEXT NOT NULL DEFAULT '123456'"
            )
        if "last_code_pin" not in cfg_cols:
            conn.execute(
                "ALTER TABLE system_settings ADD COLUMN last_code_pin TEXT NOT NULL DEFAULT '123456'"
            )

        cfg_count = conn.execute("SELECT COUNT(*) FROM system_settings").fetchone()[0]
        if cfg_count == 0:
            conn.execute(
                """
                INSERT INTO system_settings
                    (id, campus_name, school_ip, allowed_cidr, require_wifi_match, attendance_open, enrollment_open, enroll_token, updated_at)
                VALUES (1, ?, ?, ?, 1, 1, 1, ?, ?)
                """,
                (
                    "Điểm danh Khuôn viên Trường",
                    "127.0.0.1",
                    "AUTO",
                    secrets.token_urlsafe(12),
                    local_now_iso(),
                ),
            )

        count = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
        if count == 0:
            sample_students = [
                ("23BA14282", "Nguyễn Minh Quân", "ICT-K23", 1),
                ("23BA14015", "Trần Thu Hà", "ICT-K23", 2),
                ("23BA14108", "Lê Hoàng Nam", "ICT-K23", 3),
                ("23BA14201", "Phạm Khánh Linh", "ICT-K23", 4),
            ]
            conn.executemany(
                "INSERT INTO students (student_id, full_name, class_code, import_order) VALUES (?, ?, ?, ?)",
                sample_students,
            )


def get_settings(db_path: Path = DB_PATH) -> dict[str, Any]:
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM system_settings WHERE id = 1").fetchone()
    return dict(row)


def get_teacher_pin(code_default: str = "123456", db_path: Path = DB_PATH) -> str:
    env_pin = os.getenv("SMARTCLASS_TEACHER_PIN", "").strip()
    if env_pin:
        return env_pin
    code_pin = code_default.strip() or "123456"
    try:
        with get_db(db_path) as conn:
            row = conn.execute(
                "SELECT teacher_pin, last_code_pin FROM system_settings WHERE id = 1"
            ).fetchone()
            if row:
                # Nếu người dùng vừa sửa trực tiếp dòng TEACHER_PIN trong main.py, tự đồng bộ ngay vào DB
                if (row["last_code_pin"] or "123456") != code_pin:
                    conn.execute(
                        "UPDATE system_settings SET teacher_pin = ?, last_code_pin = ?, updated_at = ? WHERE id = 1",
                        (code_pin, code_pin, local_now_iso()),
                    )
                    return code_pin
                if row["teacher_pin"]:
                    return str(row["teacher_pin"]).strip()
    except Exception:
        pass
    return code_pin


def update_teacher_pin(new_pin: str, db_path: Path = DB_PATH) -> None:
    cleaned = new_pin.strip()
    if len(cleaned) < 4:
        raise ValueError("Mã PIN mới phải có ít nhất 4 ký tự.")
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE system_settings SET teacher_pin = ?, updated_at = ? WHERE id = 1",
            (cleaned, local_now_iso()),
        )


def update_settings(
    *,
    campus_name: str | None = None,
    school_ip: str | None = None,
    allowed_cidr: str | None = None,
    require_wifi_match: bool | None = None,
    attendance_open: bool | None = None,
    enrollment_open: bool | None = None,
    rotate_enroll_token: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    cur = get_settings(db_path)
    new_token = secrets.token_urlsafe(12) if rotate_enroll_token else cur["enroll_token"]
    now = local_now_iso()

    with get_db(db_path) as conn:
        conn.execute(
            """
            UPDATE system_settings
            SET campus_name = ?,
                school_ip = ?,
                allowed_cidr = ?,
                require_wifi_match = ?,
                attendance_open = ?,
                enrollment_open = ?,
                enroll_token = ?,
                updated_at = ?
            WHERE id = 1
            """,
            (
                (campus_name.strip() if campus_name else cur["campus_name"]),
                school_ip if school_ip is not None else cur["school_ip"],
                allowed_cidr if allowed_cidr is not None else cur["allowed_cidr"],
                (1 if require_wifi_match else 0)
                if require_wifi_match is not None
                else cur["require_wifi_match"],
                (1 if attendance_open else 0)
                if attendance_open is not None
                else cur["attendance_open"],
                (1 if enrollment_open else 0)
                if enrollment_open is not None
                else cur["enrollment_open"],
                new_token,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM system_settings WHERE id = 1").fetchone()
    return dict(row)


def get_next_import_order_base(db_path: Path = DB_PATH) -> int:
    with get_db(db_path) as conn:
        max_ord = conn.execute(
            "SELECT COALESCE(MAX(import_order), 0) FROM students"
        ).fetchone()[0]
    return int(max_ord) + 1


def upsert_student(
    student_id: str,
    full_name: str,
    class_code: str = "ICT-K23",
    import_order: int | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    sid = student_id.strip().upper()
    name = full_name.strip()
    cls = class_code.strip().upper() or "DEFAULT"
    with get_db(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM students WHERE student_id = ?", (sid,)
        ).fetchone()
        if existing is None:
            resolved_order = (
                import_order
                if import_order is not None
                else int(
                    conn.execute(
                        "SELECT COALESCE(MAX(import_order), 0) + 1 FROM students"
                    ).fetchone()[0]
                )
            )
            conn.execute(
                "INSERT INTO students (student_id, full_name, class_code, import_order) VALUES (?, ?, ?, ?)",
                (sid, name, cls, resolved_order),
            )
        else:
            if import_order is not None:
                conn.execute(
                    "UPDATE students SET full_name = ?, class_code = ?, import_order = ? WHERE student_id = ?",
                    (name, cls, import_order, sid),
                )
            else:
                conn.execute(
                    "UPDATE students SET full_name = ?, class_code = ? WHERE student_id = ?",
                    (name, cls, sid),
                )
        row = conn.execute(
            "SELECT * FROM students WHERE student_id = ?", (sid,)
        ).fetchone()
    return dict(row)


def delete_students(student_ids: list[str], db_path: Path = DB_PATH) -> int:
    cleaned = [s.strip().upper() for s in student_ids if s and s.strip()]
    if not cleaned:
        return 0
    placeholders = ",".join("?" for _ in cleaned)
    avatar_paths: list[str] = []
    with get_db(db_path) as conn:
        rows = conn.execute(
            f"SELECT avatar_rel_path FROM students WHERE student_id IN ({placeholders})",
            cleaned,
        ).fetchall()
        avatar_paths = [r["avatar_rel_path"] for r in rows if r["avatar_rel_path"]]
        cur = conn.execute(
            f"DELETE FROM students WHERE student_id IN ({placeholders})",
            cleaned,
        )
        deleted_count = cur.rowcount

    if db_path == DB_PATH:
        base_photos = PHOTOS_DIR.resolve()
        for rel in avatar_paths:
            try:
                target = (base_photos / rel).resolve()
                if target.is_relative_to(base_photos) and target.is_file():
                    target.unlink(missing_ok=True)
            except Exception:
                pass
    return deleted_count


def delete_student(student_id: str, db_path: Path = DB_PATH) -> bool:
    return delete_students([student_id], db_path=db_path) > 0


def list_students(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.*,
                   COUNT(fe.id) AS vector_count
            FROM students s
            LEFT JOIN face_embeddings fe ON fe.student_id = s.student_id
            GROUP BY s.student_id
            ORDER BY COALESCE(s.import_order, s.rowid) ASC, s.rowid ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_student(student_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    sid = student_id.strip().upper()
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM students WHERE student_id = ?", (sid,)
        ).fetchone()
    return dict(row) if row else None


def set_face_lock(student_id: str, locked: bool, db_path: Path = DB_PATH) -> bool:
    sid = student_id.strip().upper()
    with get_db(db_path) as conn:
        cur = conn.execute(
            "UPDATE students SET is_face_locked = ? WHERE student_id = ?",
            (1 if locked else 0, sid),
        )
    return cur.rowcount > 0


def sanitize_sid_filename(student_id: str) -> str:
    return "".join(ch for ch in student_id.strip().upper() if ch.isalnum() or ch in ("-", "_")) or "UNKNOWN"


def save_profile_photo_bytes(student_id: str, jpg_bytes: bytes) -> str:
    safe_name = f"{sanitize_sid_filename(student_id)}.jpg"
    PROFILES_PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    target = PROFILES_PHOTO_DIR / safe_name
    target.write_bytes(jpg_bytes)
    return f"profiles/{safe_name}"


def save_checkin_photo_bytes(
    student_id: str, jpg_bytes: bytes, checkin_date: str | None = None
) -> str:
    day = checkin_date or local_today_str()
    safe_name = f"{sanitize_sid_filename(student_id)}.jpg"
    day_dir = CHECKINS_PHOTO_DIR / day
    day_dir.mkdir(parents=True, exist_ok=True)
    target = day_dir / safe_name
    target.write_bytes(jpg_bytes)
    return f"checkins/{day}/{safe_name}"


def save_student_embeddings(
    student_id: str,
    pose_vectors: list[tuple[str, np.ndarray, float]],
    lock_after_save: bool = True,
    avatar_rel_path: str | None = None,
    db_path: Path = DB_PATH,
) -> None:
    sid = student_id.strip().upper()
    if not pose_vectors:
        raise ValueError("Không có vector khuôn mặt hợp lệ để lưu.")

    normalized_items: list[tuple[str, np.ndarray, float]] = []
    stack: list[np.ndarray] = []
    for label, vec, quality in pose_vectors:
        arr = np.asarray(vec, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(arr))
        if norm < 1e-8:
            raise ValueError("Vector đặc trưng khuôn mặt bị rỗng.")
        arr = arr / norm
        normalized_items.append((label, arr, float(quality)))
        stack.append(arr)

    centroid = np.mean(np.stack(stack, axis=0), axis=0).astype(np.float32)
    centroid /= max(float(np.linalg.norm(centroid)), 1e-8)
    avg_quality = float(np.mean([q for _, _, q in normalized_items]))
    normalized_items.append(("centroid", centroid, avg_quality))

    now = local_now_iso()
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM face_embeddings WHERE student_id = ?", (sid,))
        for label, arr, quality in normalized_items:
            conn.execute(
                """
                INSERT INTO face_embeddings (student_id, pose_label, embedding, dim, quality_score, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, label, arr.tobytes(), int(arr.size), quality, now),
            )
        if avatar_rel_path is not None:
            conn.execute(
                """
                UPDATE students
                SET is_face_locked = ?, enrolled_at = ?, avatar_rel_path = ?
                WHERE student_id = ?
                """,
                (1 if lock_after_save else 0, now, avatar_rel_path, sid),
            )
        else:
            conn.execute(
                """
                UPDATE students
                SET is_face_locked = ?, enrolled_at = ?
                WHERE student_id = ?
                """,
                (1 if lock_after_save else 0, now, sid),
            )


def load_student_embeddings(
    student_id: str, db_path: Path = DB_PATH
) -> dict[str, np.ndarray]:
    sid = student_id.strip().upper()
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT pose_label, embedding, dim FROM face_embeddings WHERE student_id = ?",
            (sid,),
        ).fetchall()
    result: dict[str, np.ndarray] = {}
    for r in rows:
        vec = np.frombuffer(r["embedding"], dtype=np.float32)
        if vec.size == r["dim"]:
            result[r["pose_label"]] = vec
    return result


def record_daily_attendance(
    student_id: str,
    client_ip: str,
    liveness_score: float,
    flash_score: float,
    similarity_score: float,
    challenge_log: str,
    checkin_photo_rel_path: str | None = None,
    checkin_date: str | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    sid = student_id.strip().upper()
    day = checkin_date or local_today_str()
    now = local_now_iso()
    with get_db(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM attendance_logs WHERE checkin_date = ? AND student_id = ?",
            (day, sid),
        ).fetchone()
        if existing is not None:
            time_part = existing["checked_in_at"].split("T")[-1][:8]
            raise ValueError(
                f"Hôm nay ({day}) sinh viên {sid} đã điểm danh rồi (lúc {time_part})."
            )

        conn.execute(
            """
            INSERT INTO attendance_logs
                (checkin_date, student_id, client_ip, liveness_score, flash_score, similarity_score, challenge_log, checked_in_at, checkin_photo_rel_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                day,
                sid,
                client_ip,
                round(float(liveness_score), 4),
                round(float(flash_score), 4),
                round(float(similarity_score), 4),
                challenge_log,
                now,
                checkin_photo_rel_path,
            ),
        )
        row = conn.execute(
            """
            SELECT al.*, s.full_name, s.class_code, s.avatar_rel_path
            FROM attendance_logs al
            JOIN students s ON s.student_id = al.student_id
            WHERE al.checkin_date = ? AND al.student_id = ?
            """,
            (day, sid),
        ).fetchone()
    return dict(row)


def list_daily_attendance(
    checkin_date: str | None = None, db_path: Path = DB_PATH
) -> list[dict[str, Any]]:
    day = checkin_date or local_today_str()
    with get_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT al.*, s.full_name, s.class_code, s.avatar_rel_path
            FROM attendance_logs al
            JOIN students s ON s.student_id = al.student_id
            WHERE al.checkin_date = ?
            ORDER BY al.checked_in_at DESC
            """,
            (day,),
        ).fetchall()
    return [dict(r) for r in rows]


def clear_daily_attendance(
    checkin_date: str | None = None, db_path: Path = DB_PATH
) -> int:
    day = checkin_date or local_today_str()
    with get_db(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM attendance_logs WHERE checkin_date = ?", (day,)
        )
    return cur.rowcount
