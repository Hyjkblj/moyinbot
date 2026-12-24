from fastapi.testclient import TestClient

from app.core.database import get_connection
from app.services.security import hash_password, utc_now_iso


def provision_teacher(
    *,
    employee_no: str,
    name: str = "管理教师",
    password: str = "Pass1234",
    role: str = "teacher",
) -> None:
    now = utc_now_iso()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO teacher_accounts
                (employee_no, name, password_hash, status, role, created_at, updated_at)
            VALUES (?, ?, ?, 'active', ?, ?, ?)
            """,
            (employee_no, name, hash_password(password), role, now, now),
        )


def bind_student_phone(student_no: str, phone: str | None = None) -> None:
    if phone is None:
        digits = "".join(ch for ch in student_no if ch.isdigit())[-8:].rjust(8, "0")
        phone = "138" + digits
    with get_connection() as connection:
        connection.execute(
            "UPDATE student_accounts SET phone=?, phone_verified_at=? WHERE student_no=?",
            (phone, utc_now_iso(), student_no),
        )


def allow_student_registration(entries: list[dict[str, str]]) -> None:
    """Seed the administrator-owned registration allowlist for a test roster."""

    now = utc_now_iso()
    with get_connection() as connection:
        for entry in entries:
            student_no = str(entry.get("studentNo", "")).strip()
            name = str(entry.get("name", "")).strip()
            if not student_no or not name:
                continue
            existing = connection.execute(
                "SELECT id FROM registration_allowlist WHERE student_no = ?",
                (student_no,),
            ).fetchone()
            if existing:
                connection.execute(
                    "UPDATE registration_allowlist SET name = ?, class_name = COALESCE(class_name, '') WHERE id = ?",
                    (name, existing["id"]),
                )
            else:
                connection.execute(
                    "INSERT INTO registration_allowlist (class_name, student_no, name, created_at) VALUES ('', ?, ?, ?)",
                    (student_no, name, now),
                )


def login_teacher(
    client: TestClient,
    *,
    employee_no: str,
    name: str = "管理教师",
    password: str = "Pass1234",
) -> None:
    response = client.post(
        "/api/auth/teacher/login",
        json={"name": name, "employeeNo": employee_no, "password": password},
    )
    assert response.status_code == 200
