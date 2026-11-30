import secrets
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app, g
from werkzeug.security import check_password_hash, generate_password_hash


def database():
    if "db" not in g:
        path = Path(current_app.config["DATABASE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_database(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def add_columns(db, table, columns):
    existing = {column["name"] for column in db.execute(f"PRAGMA table_info({table})")}
    added = set()
    for name, definition in columns.items():
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            added.add(name)
    return added


def prepare_demo():
    db = database()
    with current_app.open_resource("schema.sql", mode="r") as schema:
        db.executescript(schema.read())

    with db:
        db.execute("BEGIN IMMEDIATE")
        add_columns(db, "users", {
            "faculty": "TEXT",
            "study_group": "TEXT",
            "role": "TEXT NOT NULL DEFAULT 'student' CHECK (role IN ('student', 'teacher'))",
        })
        add_columns(db, "kits", {"qr_token": "TEXT"})
        loan_columns = add_columns(db, "loans", {
            "due_at": "TEXT",
            "missing": "INTEGER NOT NULL DEFAULT 0 CHECK (missing IN (0, 1))",
            "photo": "BLOB",
            "return_photo": "BLOB",
            "end_reason": "TEXT CHECK (end_reason IN ('regular', 'early'))",
            "checked_at": "TEXT",
            "checked_by": "INTEGER REFERENCES users(id)",
        })
        if "checked_at" in loan_columns:
            db.execute(
                "UPDATE loans SET checked_at = returned_at WHERE returned_at IS NOT NULL"
            )
        if "due_at" in loan_columns:
            duration = timedelta(minutes=current_app.config["LAB_SESSION_MINUTES"])
            for loan in db.execute("SELECT id, borrowed_at FROM loans").fetchall():
                deadline = datetime.fromisoformat(loan["borrowed_at"]) + duration
                db.execute(
                    "UPDATE loans SET due_at = ? WHERE id = ?",
                    (deadline.isoformat(timespec="seconds"), loan["id"]),
                )

        db.execute("DROP INDEX IF EXISTS one_active_loan_per_kit")
        db.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS one_open_loan_per_kit
               ON loans (kit_id) WHERE checked_at IS NULL"""
        )
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS kits_qr_token ON kits(qr_token)")

        db.executemany(
            """INSERT INTO kits (code, name, category, description, contents)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(code) DO NOTHING""",
            [
                ("arduino-01", "Набор Arduino № 1", "Микроконтроллеры",
                 "Для сборки простых схем и работы с цифровыми входами и выходами.",
                 "Плата Arduino Uno\nКабель USB\nМакетная плата\nСветодиоды и резисторы\nСоединительные провода"),
                ("measurement-02", "Измерительный набор № 2", "Измерения",
                 "Для измерения напряжения, тока и сопротивления в учебных схемах.",
                 "Цифровой мультиметр\nДва измерительных щупа"),
                ("esp8266-03", "Набор ESP8266 № 3", "Интернет вещей",
                 "Для подключения датчиков и передачи измерений по Wi-Fi.",
                 "Плата NodeMCU (ESP8266)\nДатчик DHT11\nКабель USB\nСоединительные провода"),
            ],
        )
        for kit in db.execute("SELECT id FROM kits WHERE qr_token IS NULL").fetchall():
            db.execute(
                "UPDATE kits SET qr_token = ? WHERE id = ?",
                (secrets.token_urlsafe(18), kit["id"]),
            )

        teacher_password_hash = generate_password_hash(current_app.config["LAB_TEACHER_PASSWORD"])
        db.execute(
            """INSERT INTO users (username, name, password_hash, role)
               VALUES ('teacher', 'Преподаватель', ?, 'teacher')
               ON CONFLICT(username) DO NOTHING""",
            (teacher_password_hash,),
        )
        teacher = db.execute(
            "SELECT id, role, password_hash FROM users WHERE username = 'teacher'"
        ).fetchone()
        if teacher["role"] != "teacher":
            raise ValueError("Логин teacher уже занят. Освободите его в базе перед обновлением.")
        if current_app.config["LAB_PRODUCTION"] and check_password_hash(
            teacher["password_hash"], "lab12345"
        ):
            db.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (teacher_password_hash, teacher["id"]),
            )
