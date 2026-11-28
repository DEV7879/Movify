"""Movify web application."""

from contextlib import closing
from datetime import timedelta
from functools import wraps
import hmac
import json
import os
from pathlib import Path
import secrets

from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for

from auth import auth, import_legacy_users, reset_digest
from discovery import Engine, MODES
from movie_media import movie_media
from web_filters import bounded, search_catalog
import re
from db import close_db, connect, get_db, initialize
from utilityFunctions import MOODS, Catalog

ROOT = Path(__file__).resolve().parent


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("auth.signin"))
        return view(*args, **kwargs)

    return wrapped


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def create_app(config=None):
    app = Flask(__name__)
    smtp_ssl = os.environ.get("MOVIFY_SMTP_SSL", "1") == "1"
    app.config.from_mapping(
        DATABASE=Path(os.environ.get("MOVIFY_DATABASE", Path(app.instance_path) / "movify.sqlite")),
        DATA_PATH=ROOT / "model/data",
        SECRET_KEY=os.environ.get("MOVIFY_SECRET_KEY"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("MOVIFY_HTTPS", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        MAX_CONTENT_LENGTH=32 * 1024,
        SMTP_HOST=os.environ.get("MOVIFY_SMTP_HOST", ""),
        SMTP_PORT=int(os.environ.get("MOVIFY_SMTP_PORT", 465 if smtp_ssl else 587)),
        SMTP_SSL=smtp_ssl,
        SMTP_USER=os.environ.get("MOVIFY_SMTP_USER", ""),
        SMTP_PASSWORD=os.environ.get("MOVIFY_SMTP_PASSWORD", ""),
        MAIL_FROM=os.environ.get("MOVIFY_MAIL_FROM", ""),
    )
    if config:
        app.config.update(config)
    if app.config["SESSION_COOKIE_SECURE"] and not app.secret_key:
        raise RuntimeError("Set MOVIFY_SECRET_KEY for a hosted HTTPS deployment")
    initialize(app.config["DATABASE"])
    if not app.secret_key:
        with closing(connect(app.config["DATABASE"])) as conn, conn:
            conn.execute(
                "INSERT OR IGNORE INTO settings (name, value) VALUES ('dev_secret', ?)",
                (secrets.token_urlsafe(48),),
            )
            app.secret_key = conn.execute("SELECT value FROM settings WHERE name = 'dev_secret'").fetchone()[
                0
            ]

    catalog = Catalog(app.config["DATA_PATH"])
    app.extensions["catalog"] = catalog
    engine = Engine(catalog)
    app.extensions["engine"] = engine
    app.teardown_appcontext(close_db)
    app.register_blueprint(auth)
    app.cli.add_command(import_legacy_users)
    app.jinja_env.globals["csrf_token"] = csrf_token
    languages = {
        "en": "English",
        "hi": "Hindi",
        "ko": "Korean",
        "ta": "Tamil",
        "te": "Telugu",
        "ml": "Malayalam",
        "kn": "Kannada",
        "fr": "French",
        "es": "Spanish",
        "de": "German",
        "ja": "Japanese",
        "it": "Italian",
        "zh": "Chinese",
        "bn": "Bengali",
        "ru": "Russian",
        "mr": "Marathi",
        "pa": "Punjabi",
        "pt": "Portuguese",
        "ar": "Arabic",
    }
    app.add_template_filter(lambda code: languages.get(code, code or "Unknown language"), "language_name")

    @app.before_request
    def verify_csrf():
        if request.method == "POST":
            expected = session.get("csrf_token", "")
            supplied = request.form.get("_csrf", "")
            if not expected or not supplied.isascii() or not hmac.compare_digest(expected, supplied):
                abort(400, "This form expired. Reload the page and try again.")

    @app.after_request
    def browser_protection(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' https:; frame-src https://www.youtube-nocookie.com; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
        if app.config["SESSION_COOKIE_SECURE"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def request_error(error):
        return render_template("error.html", code=error.code, message=error.description), error.code

    def find_movie(movie_id):
        movie = catalog.movies.get(movie_id)
        if movie is None:
            abort(404, "That movie is missing from the catalog.")
        return movie

    def current_library():
        return (
            get_db()
            .execute(
                "SELECT * FROM library WHERE user_id = ? ORDER BY updated_at DESC, movie_id",
                (g.user["id"],),
            )
            .fetchall()
        )

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            featured=sorted((m for m in catalog.movies.values() if m.trend), key=lambda m: m.trend)[:12],
            refreshed=catalog.refreshed,
        )

    @app.route("/choices", methods=["GET", "POST"])
    @login_required
    def choices():
        selected_genres = json.loads(g.user["genres"])
        selected_cast = json.loads(g.user["cast"])
        selected_languages = json.loads(g.user["languages"])
        if request.method == "POST":
            selected_genres = list(dict.fromkeys(request.form.getlist("genres")))
            selected_cast = list(dict.fromkeys(request.form.getlist("cast")))
            if (
                len(selected_genres) > 3
                or len(selected_cast) > 5
                or len(selected_languages) > 5
                or set(selected_languages) - set(catalog.languages)
                or set(selected_genres) - set(catalog.genres)
                or set(selected_cast) - set(catalog.cast)
            ):
                return render_template(
                    "choices.html",
                    catalog=catalog,
                    selected_genres=selected_genres,
                    selected_cast=selected_cast,
                    selected_languages=selected_languages,
                    error="Choose up to three genres and five cast members.",
                ), 400
            db = get_db()
            with db:
                db.execute(
                    "UPDATE users SET genres = ?, cast = ?, languages = ? WHERE id = ?",
                    (
                        json.dumps(selected_genres),
                        json.dumps(selected_cast),
                        json.dumps(selected_languages),
                        g.user["id"],
                    ),
                )
            flash("Preferences saved.")
            return redirect(url_for("recommendations"))
        nonce = session.pop("new_key_nonce", None)
        return render_template(
            "choices.html",
            catalog=catalog,
            selected_genres=selected_genres,
            selected_languages=selected_languages,
            selected_cast=selected_cast,
            key=reset_digest(nonce, "recovery")[:32] if nonce else None,
        )

    def ranked():
        args = request.args
        mode = args.get("mode", "hybrid")
        k = bounded(args, "k", 10, 1, 20)
        diversity = bounded(args, "diversity", 0, 0, 100)
        if mode not in MODES:
            abort(400, "Choose a listed recommendation algorithm.")
        seeds = []
        for raw in args.getlist("seed"):
            raw = raw.strip()
            if not raw:
                continue
            if len(raw) > 180:
                abort(400, "Favorite title is too long.")
            match = re.search(r"\[(\d+)\]$", raw)
            if match or raw.isdecimal():
                mid = int(match[1] if match else raw)
            else:
                matches = [m.id for m in catalog.movies.values() if m.title.casefold() == raw.casefold()]
                if len(matches) != 1:
                    abort(400, "Select a favorite from the title suggestions.")
                mid = matches[0]
            if mid not in catalog.movies:
                abort(400, "Unknown favorite.")
            if mid not in seeds:
                seeds.append(mid)
        if len(seeds) > 5:
            abort(400, "Choose up to five favorites.")
        history = current_library() if g.user else []
        prefs = [json.loads(g.user[key]) if g.user else [] for key in ("genres", "cast", "languages")]
        prompt = args.get("prompt", "").strip()[:400]
        picks, fallback = engine.recommend(mode, k, diversity, seeds, prompt, history, *prefs)
        return picks, dict(
            mode=mode,
            k=k,
            diversity=diversity,
            seeds=[catalog.movies[i] for i in seeds],
            prompt=prompt,
            fallback=fallback,
            history=history,
        )

    @app.get("/api/recommendations")
    def api_recommendations():
        picks, params = ranked()
        return jsonify(
            version=engine.report["version"],
            mode=params["mode"],
            fallback=params["fallback"],
            movies=[
                dict(id=r["movie"].id, title=r["movie"].title, score=r["score"], reason=r["reason"])
                for r in picks
            ],
        )

    @app.get("/api/titles")
    def autocomplete():
        return jsonify(
            [
                dict(id=m.id, title=m.title, year=m.year)
                for m in catalog.suggest(request.args.get("q", "")[:120])
            ]
        )

    @app.get("/evaluation")
    def evaluation():
        return render_template("evaluation.html", report=engine.report, total=len(catalog.movies))

    @app.get("/recommendations")
    @login_required
    def recommendations():
        picks, params = ranked()
        history = params["history"]
        blocked = {r["movie_id"] for r in history if r["watched"] or r["rating"] or r["dismissed"]}
        anchor = next(
            (
                catalog.movies[r["movie_id"]]
                for r in history
                if r["watched"] and not r["dismissed"] and r["movie_id"] in engine.positions
            ),
            None,
        )
        related = [m for m, _ in engine.similar(anchor.id, 40) if m.id not in blocked][:6] if anchor else []
        gems = sorted(
            (
                m
                for m in catalog.movies.values()
                if 50 <= m.votes <= 500 and m.rating >= 7 and m.id not in blocked
            ),
            key=lambda m: (-m.rating, -m.votes),
        )[:6]
        return render_template(
            "recommendations.html",
            picks=picks,
            modes=MODES,
            anchor=anchor,
            related=related,
            gems=gems,
            **params,
        )

    @app.get("/discover")
    def discover():
        matches, q, filters = search_catalog(catalog, request.args)
        page = bounded(request.args, "page", 1, 1, 10000)
        start = (page - 1) * 24
        paging = request.args.to_dict()
        paging.pop("page", None)
        return render_template(
            "discover.html",
            movies=matches[start : start + 24],
            q=q,
            catalog=catalog,
            page=page,
            has_next=len(matches) > start + 24,
            paging=paging,
            moods=MOODS,
            **filters,
        )

    @app.get("/person/<path:name>")
    def person(name):
        films = [m for m in catalog.popular if name in m.cast or name in m.director.split(", ")]
        if not films:
            abort(404)
        return render_template("person.html", name=name, movies=films)

    @app.get("/getByGenre")
    @app.get("/getByYear")
    def filter_movies():
        key = "genre" if request.path.endswith("Genre") else "year"
        value = request.args.get(key, "")
        allowed = catalog.genres if key == "genre" else catalog.years
        if value not in allowed:
            return jsonify(error=f"Choose a valid {key}."), 400
        movies = catalog.browse(**{key: value}, limit=6)
        return jsonify(
            movies=[
                {
                    "id": item.id,
                    "title": item.title,
                    "poster": item.poster,
                    "url": url_for("movie", movie_id=item.id),
                }
                for item in movies
            ]
        )

    @app.get("/movie/id/<int:movie_id>")
    def movie(movie_id):
        item = find_movie(movie_id)
        state = (
            get_db()
            .execute("SELECT * FROM library WHERE user_id = ? AND movie_id = ?", (g.user["id"], movie_id))
            .fetchone()
            if g.user
            else None
        )
        if g.user:
            db = get_db()
            with db:
                db.execute(
                    "INSERT INTO activity (user_id,movie_id,event,model) VALUES (?,?,'view',?)",
                    (g.user["id"], movie_id, engine.report["version"]),
                )
        region = request.args.get("region", "IN").upper()
        if not re.fullmatch("[A-Z]{2}", region):
            abort(400, "Use a two-letter region.")
        excluded = (
            {r["movie_id"] for r in current_library() if r["watched"] or r["rating"] or r["dismissed"]}
            if g.user
            else set()
        )
        related = [
            (m, similarity)
            for m, similarity in engine.similar(item.id, min(100, 6 + len(excluded)))
            if m.id not in excluded and m.id != item.id
        ][:6]
        return render_template(
            "movie.html",
            movie=item,
            related=related,
            state=state,
            media=movie_media(item.id, region),
            region=region,
        )

    @app.get("/watch/id/<int:movie_id>")
    def watch(movie_id):
        region = request.args.get("region", "IN").upper()
        if not re.fullmatch("[A-Z]{2}", region):
            abort(400, "Use a two-letter region.")
        return render_template(
            "watch.html", movie=find_movie(movie_id), region=region, media=movie_media(movie_id, region)
        )

    @app.get("/movie/<path:title>")
    @app.get("/watch/<path:title>")
    def legacy_movie(title):
        title = title.casefold()
        matches = [item for item in catalog.movies.values() if item.title.casefold() == title]
        if not matches:
            abort(404, "That movie is missing from the catalog.")
        if len(matches) > 1:
            return redirect(url_for("discover", q=matches[0].title))
        endpoint = "watch" if request.path.startswith("/watch/") else "movie"
        return redirect(url_for(endpoint, movie_id=matches[0].id), code=301)

    @app.get("/library")
    @login_required
    def library():
        tab = request.args.get("tab", "watchlist")
        filters = {"watchlist": "saved", "watched": "watched", "rated": "rating", "dismissed": "dismissed"}
        if tab not in filters:
            abort(404)
        entries = [
            (catalog.movies[row["movie_id"]], row)
            for row in current_library()
            if row[filters[tab]] and row["movie_id"] in catalog.movies
        ]
        return render_template("library.html", entries=entries, tab=tab)

    @app.post("/library/<int:movie_id>")
    @login_required
    def update_library(movie_id):
        find_movie(movie_id)
        field = request.form.get("field")
        value = request.form.get("value", type=int)
        allowed = {"saved": {0, 1}, "watched": {0, 1}, "dismissed": {0, 1}, "rating": range(11)}
        if field not in allowed or value not in allowed[field]:
            abort(400, "That library change is invalid.")
        db = get_db()
        with db:
            db.execute(
                f"""
                INSERT INTO library (user_id, movie_id, {field}) VALUES (?, ?, ?)
                ON CONFLICT (user_id, movie_id) DO UPDATE SET {field} = excluded.{field}, updated_at = unixepoch()
            """,
                (g.user["id"], movie_id, None if field == "rating" and value == 0 else value),
            )
            if field == "rating" and value:
                db.execute("UPDATE library SET watched=1 WHERE user_id=? AND movie_id=?", (g.user["id"], movie_id))
            db.execute(
                """
                DELETE FROM library WHERE user_id = ? AND movie_id = ? AND saved = 0 AND watched = 0 AND rating IS NULL AND dismissed=0
            """,
                (g.user["id"], movie_id),
            )
            db.execute(
                "INSERT INTO activity (user_id,movie_id,event,value,model) VALUES (?,?,?,?,?)",
                (g.user["id"], movie_id, field, value, engine.report["version"]),
            )
        flash("Library updated.")
        return redirect(url_for("movie", movie_id=movie_id), code=303)

    return app


app = create_app()

if __name__ == "__main__":
    app.run()
