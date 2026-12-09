import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import click
import qrcode
from flask import (
    Flask, abort, flash, g, redirect, render_template, request, send_file,
    session, url_for,
)
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener
from werkzeug.security import check_password_hash, generate_password_hash

from database import close_database, database, prepare_demo


app = Flask(__name__)
production = os.environ.get("LAB_PRODUCTION") == "1"
secret_key = os.environ.get("SECRET_KEY")
teacher_password = os.environ.get("LAB_TEACHER_PASSWORD", "lab12345")
base_url = os.environ.get("APP_BASE_URL", "").rstrip("/")
if production:
    origin = urlsplit(base_url)
    if (origin.scheme != "https" or not origin.hostname or origin.path
            or origin.username is not None or origin.query or origin.fragment):
        raise RuntimeError("APP_BASE_URL должен содержать HTTPS-адрес приложения.")
    if not secret_key or len(secret_key) < 32:
        raise RuntimeError("Задайте постоянный SECRET_KEY длиной не менее 32 символов.")
    if len(teacher_password) < 12:
        raise RuntimeError("Задайте LAB_TEACHER_PASSWORD длиной не менее 12 символов.")

app.config.update(
    SECRET_KEY=secret_key or secrets.token_hex(32),
    APP_BASE_URL=base_url,
    DATABASE=os.environ.get("LAB_DATABASE") or Path(app.instance_path) / "lab.sqlite3",
    LAB_PRODUCTION=production,
    LAB_TEACHER_PASSWORD=teacher_password,
    LAB_SESSION_MINUTES=max(1, int(os.environ.get("LAB_SESSION_MINUTES", "90"))),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=production,
    MAX_CONTENT_LENGTH=16 * 1024 * 1024,
)
app.teardown_appcontext(close_database)
register_heif_opener()
IRKUTSK = ZoneInfo("Asia/Irkutsk")

KIT_QUERY = """
    SELECT kits.id, kits.code, kits.name, kits.category, kits.description, kits.contents,
           CASE WHEN loans.id IS NULL THEN 'available'
                WHEN loans.returned_at IS NULL THEN 'active'
                ELSE 'review' END AS status
    FROM kits
    LEFT JOIN loans ON loans.kit_id = kits.id AND loans.checked_at IS NULL
"""
KIT_FIELD_LIMITS = {"name": 120, "category": 80, "description": 500, "contents": 3000}
SESSION_QUERY = """
    SELECT loans.id, loans.borrowed_at, loans.due_at, loans.returned_at,
           loans.missing, loans.end_reason, loans.checked_at, loans.photo IS NOT NULL AS has_photo,
           loans.return_photo IS NOT NULL AS has_return_photo,
           kits.name AS kit_name, users.name AS student_name,
           users.faculty, users.study_group
    FROM loans
    JOIN kits ON kits.id = loans.kit_id
    JOIN users ON users.id = loans.user_id
"""


@app.cli.command("seed-demo")
def seed_demo():
    """Create or upgrade the demonstration database."""
    prepare_demo()
    click.echo("Демонстрационная база готова.")


def now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@app.context_processor
def form_helpers():
    return {"csrf_token": csrf_token}


@app.template_filter("irkutsk_time")
def irkutsk_time(value):
    return datetime.fromisoformat(value).astimezone(IRKUTSK).strftime("%d.%m.%Y в %H:%M")


@app.before_request
def load_user_and_check_form():
    if request.method == "POST":
        expected = session.get("csrf_token")
        supplied = request.form.get("csrf_token", "")
        if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
            abort(400, description="Обновите страницу и отправьте форму снова.")

    g.user = None
    if "user_id" in session:
        g.user = database().execute(
            "SELECT id, name, role, faculty, study_group FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()


@app.errorhandler(413)
def too_large(_error):
    return "Снимок слишком большой. Вернитесь на предыдущую страницу и выберите фото до 15 МБ.", 413


@app.after_request
def protect_private_pages(response):
    if g.get("user") and (
        response.mimetype == "text/html" or request.endpoint in {"kit_qr", "session_photo"}
    ):
        response.headers["Cache-Control"] = "no-store"
    return response


def role_required(role):
    def decorator(view):
        @wraps(view)
        def protected_view(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login"), code=303)
            if g.user["role"] != role:
                abort(403)
            if role == "student" and not (g.user["faculty"] and g.user["study_group"]):
                return redirect(url_for("profile"), code=303)
            return view(*args, **kwargs)
        return protected_view
    return decorator


PROFILE_FIELDS = {"name": 120, "faculty": 120, "study_group": 40}


def profile_fields():
    return {field: " ".join(request.form.get(field, "").split()) for field in PROFILE_FIELDS}


def profile_errors(fields):
    errors = {}
    for field, limit in PROFILE_FIELDS.items():
        if not fields[field]:
            errors[field] = "Заполните это поле."
        elif len(fields[field]) > limit:
            errors[field] = f"Максимум {limit} символов."
    return errors


@app.get("/")
def home():
    if g.user is None:
        return redirect(url_for("register"))
    return redirect(url_for("teacher_dashboard" if g.user["role"] == "teacher" else "scan"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("home"))

    errors = {}
    if request.method == "POST":
        fields = profile_fields()
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        errors = profile_errors(fields)
        if not re.fullmatch(r"[a-z0-9_-]{3,40}", username):
            errors["username"] = "Используйте 3–40 символов: латинские буквы, цифры, дефис или подчёркивание."
        elif username == "teacher":
            errors["username"] = "Этот логин зарезервирован. Выберите другой."
        if not 8 <= len(password) <= 128:
            errors["password"] = "Введите пароль длиной от 8 до 128 символов."
        elif not password.strip():
            errors["password"] = "Пароль не может состоять только из пробелов."
        elif len(set(password)) == 1:
            errors["password"] = "Пароль не может состоять из одного повторяющегося символа."
        if not errors:
            db = database()
            with db:
                user = db.execute(
                    """INSERT INTO users (name, faculty, study_group, username, password_hash)
                       VALUES (:name, :faculty, :study_group, :username, :password_hash)
                       ON CONFLICT(username) DO NOTHING""",
                    dict(fields, username=username, password_hash=generate_password_hash(password)),
                )
            if user.rowcount:
                session.clear()
                session["user_id"] = user.lastrowid
                return redirect(url_for("scan"), code=303)
            errors["username"] = "Этот логин уже занят. Выберите другой."

    return render_template("register.html", editing=False, values=request.form, errors=errors)


@app.route("/profile", methods=["GET", "POST"])
def profile():
    if g.user is None:
        return redirect(url_for("login"))
    if g.user["role"] != "student":
        abort(403)

    errors = {}
    if request.method == "POST":
        fields = profile_fields()
        errors = profile_errors(fields)
        if not errors:
            db = database()
            with db:
                db.execute(
                    """UPDATE users SET name = :name, faculty = :faculty, study_group = :study_group
                       WHERE id = :id""",
                    dict(fields, id=g.user["id"]),
                )
            return redirect(url_for("scan"), code=303)

    values = request.form if request.method == "POST" else dict(g.user)
    return render_template("register.html", editing=True, values=values, errors=errors)


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("home"))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = database().execute(
            "SELECT id, password_hash FROM users WHERE username = ?", (username,)
        ).fetchone()
        if user is not None and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            return redirect(url_for("home"), code=303)
        flash("Проверьте логин и пароль.", "error")

    return render_template("login.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"), code=303)


@app.get("/scan")
@role_required("student")
def scan():
    return render_template("scan.html")


@app.get("/catalog")
@role_required("student")
def catalog():
    kits = database().execute(KIT_QUERY + " ORDER BY kits.id").fetchall()
    return render_template("catalog.html", kits=kits)


@app.get("/kits/<code>/qr.png")
@role_required("teacher")
def kit_qr(code):
    kit = database().execute("SELECT qr_token FROM kits WHERE code = ?", (code,)).fetchone()
    if kit is None or not kit["qr_token"]:
        abort(404)

    base = app.config["APP_BASE_URL"] or request.url_root.rstrip("/")
    target = base + url_for("intake", token=kit["qr_token"])
    buffer = BytesIO()
    qrcode.make(target).save(buffer, format="PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png", download_name=f"{code}.png", max_age=0)


def photo_jpeg(upload, missing_message="Сделайте фото содержимого ящика."):
    if upload is None or not upload.filename:
        raise ValueError(missing_message)
    try:
        with Image.open(upload.stream, formats=["JPEG", "PNG", "WEBP", "HEIF", "AVIF"]) as image:
            if image.width * image.height > 50_000_000:
                raise ValueError("Выберите снимок с разрешением до 50 мегапикселей.")
            photo = ImageOps.exif_transpose(image).convert("RGB")
            photo.thumbnail((1800, 1800))
            data = BytesIO()
            photo.save(data, format="JPEG", quality=86)
            return data.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise ValueError("Не удалось прочитать фото. Сделайте снимок заново.") from error


@app.route("/qr/<token>", methods=["GET", "POST"])
@role_required("student")
def intake(token):
    db = database()
    kit = db.execute(KIT_QUERY + " WHERE kits.qr_token = ?", (token,)).fetchone()
    if kit is None:
        abort(404)

    minutes = app.config["LAB_SESSION_MINUTES"]
    if request.method == "POST" and kit["status"] == "available":
        try:
            photo = photo_jpeg(request.files.get("photo"))
        except ValueError as error:
            flash(str(error), "error")
            return render_template("kit.html", kit=kit, minutes=minutes), 400

        started = now()
        deadline = started + timedelta(minutes=minutes)
        with db:
            result = db.execute(
                """INSERT INTO loans (kit_id, user_id, borrowed_at, due_at, missing, photo)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(kit_id) WHERE checked_at IS NULL DO NOTHING""",
                (kit["id"], g.user["id"], started.isoformat(), deadline.isoformat(),
                 int(request.form.get("missing") == "1"), photo),
            )
        if result.rowcount:
            flash("Сессия началась. Фото комплекта сохранено.", "success")
            return redirect(url_for("my_loans"), code=303)
        flash("Комплект уже занят. Отсканируйте QR другого ящика.", "error")
        return redirect(url_for("intake", token=token), code=303)

    return render_template("kit.html", kit=kit, minutes=minutes)


@app.get("/sessions")
@role_required("student")
def my_loans():
    loans = database().execute(
        SESSION_QUERY + " WHERE loans.user_id = ? ORDER BY loans.id DESC", (g.user["id"],)
    ).fetchall()
    return render_template("loans.html", loans=loans, server_now=now().isoformat())


@app.post("/sessions/<int:loan_id>/close")
@role_required("student")
def close_session(loan_id):
    db = database()
    loan = db.execute(
        "SELECT due_at, returned_at FROM loans WHERE id = ? AND user_id = ?",
        (loan_id, g.user["id"]),
    ).fetchone()
    if loan is None:
        abort(404)
    if loan["returned_at"]:
        return redirect(url_for("my_loans"), code=303)

    action = request.form.get("action")
    if action not in {"early", "regular"}:
        abort(400)

    ended = now()
    early = ended < datetime.fromisoformat(loan["due_at"])
    if early and action == "regular":
        flash("До конца пары используйте кнопку «Завершить досрочно».", "error")
        return redirect(url_for("my_loans"), code=303)

    try:
        photo = photo_jpeg(
            request.files.get("return_photo"), "Сделайте фото содержимого ящика перед сдачей."
        )
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("my_loans"), code=303)

    with db:
        result = db.execute(
            """UPDATE loans SET returned_at = ?, end_reason = ?, return_photo = ?
               WHERE id = ? AND user_id = ? AND returned_at IS NULL""",
            (ended.isoformat(), "early" if early else "regular", photo, loan_id, g.user["id"]),
        )
    if result.rowcount:
        flash("Фото сдачи сохранено. Передайте комплект преподавателю на проверку.", "success")
    return redirect(url_for("my_loans"), code=303)


@app.get("/sessions/<int:loan_id>/photo", defaults={"at_return": False})
@app.get("/sessions/<int:loan_id>/return-photo", defaults={"at_return": True})
def session_photo(loan_id, at_return):
    if g.user is None:
        abort(404)
    column = "return_photo" if at_return else "photo"
    row = database().execute(
        f"""SELECT {column} AS photo FROM loans
            WHERE id = ? AND (user_id = ? OR ?)""",
        (loan_id, g.user["id"], g.user["role"] == "teacher"),
    ).fetchone()
    if row is None or row["photo"] is None:
        abort(404)
    filename = "комплект-перед-сдачей.jpg" if at_return else "комплект-при-получении.jpg"
    return send_file(BytesIO(row["photo"]), mimetype="image/jpeg", download_name=filename)


@app.get("/teacher")
@role_required("teacher")
def teacher_dashboard():
    db = database()
    loans = db.execute(SESSION_QUERY + " ORDER BY loans.id DESC").fetchall()
    kits = db.execute(KIT_QUERY + " ORDER BY kits.id").fetchall()
    return render_template(
        "teacher.html", kits=kits, server_now=now().isoformat(),
        active=[loan for loan in loans if not loan["returned_at"]],
        review=[loan for loan in loans if loan["returned_at"] and not loan["checked_at"]],
        checked=[loan for loan in loans if loan["checked_at"]],
    )


@app.route("/teacher/kits/new", methods=["GET", "POST"])
@app.route("/teacher/kits/<int:kit_id>/edit", methods=["GET", "POST"])
@role_required("teacher")
def teacher_kit_form(kit_id=None):
    db = database()
    kit = None
    if kit_id is not None:
        kit = db.execute(KIT_QUERY + " WHERE kits.id = ?", (kit_id,)).fetchone()
        if kit is None:
            abort(404)
        if kit["status"] != "available":
            flash("Изменить комплект можно после подтверждения возврата.", "error")
            return redirect(url_for("teacher_dashboard", _anchor="labels"), code=303)

    if request.method == "GET":
        values = dict(kit) if kit else {}
        return render_template("kit-form.html", kit=kit, values=values, limits=KIT_FIELD_LIMITS)

    values = {field: request.form.get(field, "").strip() for field in KIT_FIELD_LIMITS}
    values["contents"] = "\n".join(
        line.strip() for line in values["contents"].splitlines() if line.strip()
    )
    values["code"] = kit["code"] if kit else request.form.get("code", "").strip().lower()
    if any(not values[field] or len(values[field]) > limit for field, limit in KIT_FIELD_LIMITS.items()):
        flash("Заполните все поля и проверьте ограничения по длине.", "error")
    elif kit is None and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", values["code"]):
        flash("Введите код ящика из 1–40 латинских букв, цифр, дефисов или подчёркиваний. Начните с буквы или цифры.", "error")
    else:
        fields = tuple(values[field] for field in KIT_FIELD_LIMITS)
        with db:
            if kit is None:
                result = db.execute(
                    """INSERT INTO kits (name, category, description, contents, code, qr_token)
                       VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(code) DO NOTHING""",
                    (*fields, values["code"], secrets.token_urlsafe(18)),
                )
            else:
                result = db.execute(
                    """UPDATE kits SET name = ?, category = ?, description = ?, contents = ?
                       WHERE id = ? AND NOT EXISTS (
                           SELECT 1 FROM loans WHERE kit_id = kits.id AND checked_at IS NULL
                       )""",
                    (*fields, kit_id),
                )
        if result.rowcount:
            flash("Комплект обновлён." if kit else "Комплект добавлен. QR-этикетка готова.", "success")
            return redirect(url_for("teacher_dashboard", _anchor="labels"), code=303)
        if kit:
            flash("Комплект уже выдан. Изменить его можно после подтверждения возврата.", "error")
            return redirect(url_for("teacher_dashboard", _anchor="labels"), code=303)
        flash("Комплект с таким кодом ящика уже существует.", "error")
        return render_template("kit-form.html", kit=kit, values=values, limits=KIT_FIELD_LIMITS), 409

    return render_template("kit-form.html", kit=kit, values=values, limits=KIT_FIELD_LIMITS), 400


@app.post("/teacher/sessions/<int:loan_id>/check")
@role_required("teacher")
def check_session(loan_id):
    db = database()
    with db:
        result = db.execute(
            """UPDATE loans SET checked_at = ?, checked_by = ?
               WHERE id = ? AND returned_at IS NOT NULL AND checked_at IS NULL""",
            (now().isoformat(), g.user["id"], loan_id),
        )
    if result.rowcount:
        flash("Проверка отмечена. Комплект снова доступен.", "success")
    else:
        flash("Отметить можно сессию, переданную на проверку.", "error")
    return redirect(url_for("teacher_dashboard"), code=303)
