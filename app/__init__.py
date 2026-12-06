from __future__ import annotations

import os
import secrets
from datetime import timedelta
from pathlib import Path

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from sqlalchemy import event
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.human import FLOW_LABEL, KIND_LABEL, MODE_LABEL, STATUS_LABEL, fmt_points, format_dt, format_duration, minutes_value
from app.models import Setting
from app.forms import FormError
from app.security import csrf_ok, csrf_token, reject_csrf, set_admin_password
from app.storage import ensure_dirs

ROOT = Path(__file__).resolve().parent.parent


class ForceHttps:
    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        environ["wsgi.url_scheme"] = "https"
        return self.app(environ, start_response)


def create_app() -> Flask:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    app = Flask(__name__)
    data_dir = Path(os.environ.get("DATA_DIR") or (ROOT / "data"))
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    data_dir = data_dir.resolve()
    mode = os.environ.get("MODE", "local").strip().lower() or "local"
    if mode not in {"local", "lan", "internet"}:
        mode = "local"
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or "dev-insecure"
    app.config["DATA_DIR"] = str(data_dir)
    app.config["MODE"] = mode
    app.config["TIMEZONE"] = os.environ.get("TIMEZONE") or "Europe/Moscow"
    app.config["ADMIN_PASSWORD"] = os.environ.get("ADMIN_PASSWORD") or None
    app.config["MAX_CONTENT_LENGTH"] = 80 * 1024 * 1024
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + str(data_dir / "quiz.db").replace("\\", "/")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"connect_args": {"check_same_thread": False, "timeout": 30}}
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = mode in {"lan", "internet"}
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)
    if mode == "internet":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    elif mode == "lan":
        app.wsgi_app = ForceHttps(app.wsgi_app)

    db.init_app(app)
    with app.app_context():
        data_dir.mkdir(parents=True, exist_ok=True)
        ensure_dirs()

        @event.listens_for(db.engine, "connect")
        def _sqlite(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

        db.create_all()
        _migrate()
        _seed_admin(app)

    from app.blueprints.admin import bp as admin_bp
    from app.blueprints.play import bp as play_bp
    from app.blueprints.present import bp as present_bp

    app.register_blueprint(admin_bp)
    app.register_blueprint(play_bp)
    app.register_blueprint(present_bp)

    @app.context_processor
    def inject():
        blueprint = request.blueprint if request else None
        return {
            "csrf": csrf_token(),
            "show_nav": bool(session.get("admin")) and blueprint == "admin",
            "deploy_mode": app.config["MODE"],
            "kind_label": KIND_LABEL,
            "flow_label": FLOW_LABEL,
            "minutes_value": minutes_value,
            "mode_label": MODE_LABEL,
            "status_label": STATUS_LABEL,
            "fmt_points": fmt_points,
            "format_dt": format_dt,
            "format_duration": format_duration,
        }

    @app.before_request
    def check_csrf():
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return None
        if not csrf_ok():
            return reject_csrf()
        return None

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; media-src 'self'; "
            "style-src 'self'; script-src 'self'; connect-src 'self'; "
            "frame-ancestors 'self'; base-uri 'self'; form-action 'self'"
        )
        content_type = response.content_type or ""
        if content_type.startswith("text/html"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/trust")
    def trust():
        ca = data_dir / "certs" / "ca.crt"
        return render_template("trust.html", ca_ready=ca.is_file())

    @app.get("/trust/ca.crt")
    def trust_ca():
        ca = data_dir / "certs" / "ca.crt"
        if not ca.is_file():
            abort(404)
        return send_file(ca, mimetype="application/x-x509-ca-cert", download_name="ks-quiz-ca.crt")

    @app.get("/favicon.svg")
    def favicon():
        return send_file(app.static_folder + "/favicon.svg", mimetype="image/svg+xml")

    @app.errorhandler(400)
    def bad_request(_error):
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(ok=False, error="Форма устарела. Обновите страницу."), 400
        return render_template("error.html", title="Форма устарела", text="Обновите страницу и отправьте её ещё раз."), 400

    @app.errorhandler(403)
    def forbidden(_error):
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(ok=False, error="Сейчас этот ответ принять нельзя."), 403
        return render_template("error.html", title="Нельзя", text="Это действие сейчас недоступно."), 403

    @app.errorhandler(404)
    def missing(_error):
        return render_template("error.html", title="Нет такой страницы", text="Ссылка устарела или набрана с ошибкой."), 404

    @app.errorhandler(413)
    def too_large(_error):
        return render_template("error.html", title="Файл слишком большой", text="Сервер принимает один запрос до 80 МБ."), 413

    @app.errorhandler(FormError)
    def form_problem(error):
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(ok=False, error=str(error)), 400
        flash(str(error), "error")
        return redirect(request.referrer or url_for("admin.dashboard"))

    return app


def _migrate() -> None:
    from sqlalchemy import text

    question_columns = (
        ("prep_sec", "INTEGER NOT NULL DEFAULT 0"),
        ("answer_sec", "INTEGER NOT NULL DEFAULT 0"),
        ("play_with_record", "BOOLEAN NOT NULL DEFAULT 0"),
        ("media_sec", "INTEGER NOT NULL DEFAULT 0"),
    )
    for table, pair in (("quizzes", ("exam_limit_sec", "INTEGER")), ("sections", ("flow", "VARCHAR(16) NOT NULL DEFAULT 'together'"))):
        present = {row[1] for row in db.session.execute(text(f"PRAGMA table_info({table})"))}
        name, ddl = pair
        if name not in present:
            db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    present = {row[1] for row in db.session.execute(text("PRAGMA table_info(questions)"))}
    for name, ddl in question_columns:
        if name not in present:
            db.session.execute(text(f"ALTER TABLE questions ADD COLUMN {name} {ddl}"))
    db.session.commit()


def _seed_admin(app: Flask) -> None:
    row = db.session.get(Setting, "admin_password_hash")
    if row is not None:
        return
    configured = app.config.get("ADMIN_PASSWORD")
    generated = not configured
    password = configured or secrets.token_urlsafe(9)
    db.session.add(Setting(key="admin_password_hash", value=generate_password_hash(password)))
    db.session.commit()
    if generated:
        path = Path(app.config["DATA_DIR"]) / "admin_password.txt"
        path.write_text(password + "\n", encoding="utf-8")
        print("Пароль ведущего:", password)
        print("Он же записан в", path)


def reset_admin_password(password: str) -> None:
    set_admin_password(password)
    path = Path(current_app_data()) / "admin_password.txt"
    path.write_text(password + "\n", encoding="utf-8")


def current_app_data() -> str:
    from flask import current_app

    return current_app.config["DATA_DIR"]
