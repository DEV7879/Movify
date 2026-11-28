"""Account lifecycle and password recovery."""

from contextlib import closing
from email.message import EmailMessage
import hashlib
import hmac
import json
import re
import secrets
import smtplib
import ssl
import time

import click
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for
from flask.cli import with_appcontext
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_db, read_catalog

auth = Blueprint("auth", __name__)
RESET_TTL = 600
RESET_ATTEMPTS = 5
EMAIL_PATTERN = re.compile(
    r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(24))


def email_input():
    value = request.form.get("email", "").strip().lower()
    local_part = value.partition("@")[0]
    if len(value) > 254 or len(local_part) > 64 or not EMAIL_PATTERN.fullmatch(value):
        return ""
    return value


def valid_password(password):
    return 10 <= len(password) <= 128


def rate_limited(action, identifier, limit):
    now = int(time.time()) // 900
    bucket = hashlib.sha256(f"{action}:{identifier}".encode()).hexdigest()
    db = get_db()
    with db:
        count = db.execute(
            """
            INSERT INTO rate_limits (bucket, window) VALUES (?, ?)
            ON CONFLICT (bucket, window) DO UPDATE SET attempts = MIN(attempts + 1, ?)
            RETURNING attempts
        """,
            (bucket, now, limit + 1),
        ).fetchone()[0]
        db.execute("DELETE FROM rate_limits WHERE window < ?", (now - 1,))
    return count > limit


@auth.before_app_request
def load_user():
    g.user = None
    if "user_id" in session:
        user = get_db().execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
        if user is not None and user["auth_version"] == session.get("auth_version"):
            g.user = user
        else:
            session.clear()


def start_session(user):
    session.clear()
    session.update(user_id=user["id"], auth_version=user["auth_version"], _permanent=True)


@auth.route("/signup", methods=["GET", "POST"])
def signup():
    if g.user:
        return redirect(url_for("recommendations"))
    if request.method == "POST":
        email = email_input()
        password = request.form.get("password", "")
        if rate_limited("signup", request.remote_addr, 10):
            return render_template(
                "signup.html", error="Too many attempts. Try again in a few minutes.", email=email
            ), 429
        if not email or not valid_password(password):
            return render_template(
                "signup.html", error="Enter a valid email and a password of 10–128 characters.", email=email
            ), 400
        db = get_db()
        with db:
            user = db.execute(
                """
                INSERT INTO users (email, password_hash) VALUES (?, ?)
                ON CONFLICT (email) DO NOTHING
                RETURNING id, auth_version
            """,
                (email, generate_password_hash(password)),
            ).fetchone()
        if user is None:
            flash("If you already have an account, sign in or request a password reset.")
            return redirect(url_for("auth.signin"))
        start_session(user)
        nonce = secrets.token_urlsafe(24)
        key = reset_digest(nonce, "recovery")[:32]
        with db:
            db.execute(
                "UPDATE users SET recovery_hash=? WHERE id=?",
                (hashlib.sha256(key.encode()).hexdigest(), user["id"]),
            )
        session["new_key_nonce"] = nonce
        return redirect(url_for("choices"))
    return render_template("signup.html")


@auth.route("/signin", methods=["GET", "POST"])
def signin():
    if g.user:
        return redirect(url_for("recommendations"))
    if request.method == "POST":
        email = email_input()
        password = request.form.get("password", "")
        if rate_limited("signin-ip", request.remote_addr, 60) or rate_limited("signin-email", email, 12):
            return render_template(
                "signin.html", error="Too many attempts. Try again in a few minutes.", email=email
            ), 429
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        verified = len(password) <= 128 and check_password_hash(
            user["password_hash"] if user else DUMMY_HASH, password
        )
        if verified and user:
            start_session(user)
            return redirect(url_for("recommendations"))
        return render_template("signin.html", error="Invalid email or password.", email=email), 401
    return render_template("signin.html")


@auth.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


def reset_digest(challenge, code):
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode()
    return hmac.new(key, f"{challenge}:{code}".encode(), hashlib.sha256).hexdigest()


def reset_enabled():
    return bool(current_app.config["SMTP_HOST"] and current_app.config["MAIL_FROM"])


def deliver_reset(email, code):
    cfg = current_app.config
    message = EmailMessage()
    message["Subject"] = "Movify password reset code"
    message["From"] = cfg["MAIL_FROM"]
    message["To"] = email
    message.set_content(f"Your Movify code is {code}. It expires in 10 minutes.")
    context = ssl.create_default_context()
    if cfg["SMTP_SSL"]:
        smtp = smtplib.SMTP_SSL(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=8, context=context)
    else:
        smtp = smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=8)
    with closing(smtp):
        if not cfg["SMTP_SSL"]:
            smtp.starttls(context=context)
        if cfg["SMTP_USER"]:
            smtp.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
        smtp.send_message(message)


@auth.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST" and request.form.get("method") == "backup":
        if rate_limited("backup", request.remote_addr, 12):
            return render_template(
                "forgotPass.html", enabled=reset_enabled(), error="Too many attempts. Try again later."
            ), 429
        key = request.form.get("key", "").strip().lower()
        password = request.form.get("password", "")
        if not valid_password(password):
            return render_template(
                "forgotPass.html", enabled=reset_enabled(), error="Use a password of 10–128 characters."
            ), 400
        db = get_db()
        with db:
            user = db.execute(
                """
                UPDATE users SET recovery_hash=NULL, password_hash=?, auth_version=auth_version+1
                WHERE email=? AND recovery_hash=? RETURNING id
            """,
                (generate_password_hash(password), email_input(), hashlib.sha256(key.encode()).hexdigest()),
            ).fetchone()
            if user:
                db.execute("DELETE FROM password_resets WHERE user_id=?", (user["id"],))
        if user:
            session.clear()
            flash("Password updated. Sign in and generate a new recovery key.")
            return redirect(url_for("auth.signin"))
        return render_template(
            "forgotPass.html", enabled=reset_enabled(), error="Email or recovery key is incorrect."
        ), 400
    if not reset_enabled():
        return render_template("forgotPass.html", enabled=False)
    if request.method == "POST":
        if rate_limited("forgot", request.remote_addr, 12):
            return render_template(
                "forgotPass.html", enabled=True, error="Too many attempts. Try again later."
            ), 429
        email = email_input()
        now = int(time.time())
        challenge = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1000000):06d}"
        db = get_db()
        with db:
            db.execute("DELETE FROM password_resets WHERE sent_at < ?", (now - RESET_TTL,))
            queued = db.execute(
                """
                INSERT INTO password_resets (user_id, challenge, digest, sent_at)
                SELECT id, ?, ?, ? FROM users WHERE email = ?
                ON CONFLICT (user_id) DO UPDATE SET challenge = excluded.challenge,
                    digest = excluded.digest, sent_at = excluded.sent_at, attempts = 0
                WHERE password_resets.sent_at <= ?
                RETURNING user_id
            """,
                (challenge, reset_digest(challenge, code), now, email, now - 60),
            ).fetchone()
        if queued:
            session["reset_challenge"] = challenge
            try:
                deliver_reset(email, code)
            except (OSError, smtplib.SMTPException, ValueError):
                current_app.logger.warning("Password reset email could not be delivered")
                with db:
                    db.execute("DELETE FROM password_resets WHERE challenge = ?", (challenge,))
        elif "reset_challenge" not in session:
            session["reset_challenge"] = challenge
        flash("If that account can receive a reset email, enter the code from the message.")
        return redirect(url_for("auth.reset"))
    return render_template("forgotPass.html", enabled=True)


@auth.route("/account/recovery-key", methods=["GET", "POST"])
def recovery_key():
    if not g.user:
        return redirect(url_for("auth.signin"))
    if request.method == "POST":
        if rate_limited("new-key", g.user["id"], 10):
            return render_template("recovery_key.html", error="Try again later."), 429
        if not check_password_hash(g.user["password_hash"], request.form.get("password", "")):
            return render_template("recovery_key.html", error="Enter your current password."), 400
        key = secrets.token_hex(16)
        db = get_db()
        with db:
            db.execute(
                "UPDATE users SET recovery_hash=? WHERE id=? AND auth_version=?",
                (hashlib.sha256(key.encode()).hexdigest(), g.user["id"], g.user["auth_version"]),
            )
        return render_template("recovery_key.html", key=key)
    return render_template("recovery_key.html")


@auth.route("/reset", methods=["GET", "POST"])
@auth.post("/change", endpoint="legacy_change")
def reset():
    if not reset_enabled():
        return redirect(url_for("auth.forgot"))
    if request.method == "POST":
        code = request.form.get("code", "")
        password = request.form.get("password", "")
        if not re.fullmatch(r"[0-9]{6}", code) or not valid_password(password):
            return render_template(
                "reset.html", error="Enter a six-digit code and a password of 10–128 characters."
            ), 400
        db = get_db()
        challenge = session.get("reset_challenge", "")
        with db:
            updated = db.execute(
                """
                UPDATE password_resets SET attempts = attempts + 1
                WHERE challenge = ? AND sent_at >= ? AND attempts < ?
                RETURNING user_id, digest
            """,
                (challenge, int(time.time()) - RESET_TTL, RESET_ATTEMPTS),
            ).fetchone()
            if updated is not None and hmac.compare_digest(updated["digest"], reset_digest(challenge, code)):
                db.execute(
                    "UPDATE users SET password_hash = ?, recovery_hash=NULL, auth_version = auth_version + 1 WHERE id = ?",
                    (generate_password_hash(password), updated["user_id"]),
                )
                db.execute("DELETE FROM password_resets WHERE user_id = ?", (updated["user_id"],))
            else:
                return render_template(
                    "reset.html", error="The code is invalid or expired. Request a new one if needed."
                ), 400
        session.clear()
        flash("Password updated. Sign in with your new password.")
        return redirect(url_for("auth.signin"))
    return render_template("reset.html")


@click.command("import-legacy-users")
@click.argument("source", type=click.Path(exists=True, dir_okay=False))
@with_appcontext
def import_legacy_users(source):
    """Import users and preferences from an old Movify SQLite file."""
    with read_catalog(source) as legacy:
        rows = legacy.execute("""
            SELECT email, password, selected_genres, selected_cast FROM users ORDER BY id
        """).fetchall()
    db = get_db()
    imported = 0
    with db:
        for row in rows:
            email = row["email"].strip().lower()
            if not EMAIL_PATTERN.fullmatch(email) or not row["password"]:
                continue
            result = db.execute(
                """
                INSERT INTO users (email, password_hash, genres, cast) VALUES (?, ?, ?, ?)
                ON CONFLICT (email) DO NOTHING
            """,
                (
                    email,
                    generate_password_hash(row["password"]),
                    json.dumps((row["selected_genres"] or "").split("$") if row["selected_genres"] else []),
                    json.dumps((row["selected_cast"] or "").split("$") if row["selected_cast"] else []),
                ),
            )
            imported += result.rowcount
    click.echo(f"Imported {imported} account(s).")


@auth.cli.command("issue-recovery-key")
@click.argument("email")
@with_appcontext
def issue_recovery_key(email):
    """Issue a backup key locally after verifying the account owner's identity."""
    key = secrets.token_hex(16)
    db = get_db()
    with db:
        row = db.execute(
            "UPDATE users SET recovery_hash=? WHERE email=? RETURNING id",
            (hashlib.sha256(key.encode()).hexdigest(), email.strip().lower()),
        ).fetchone()
        if row is None:
            raise click.ClickException("Account not found.")
    click.echo(key)
