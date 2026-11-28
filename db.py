from contextlib import closing
from pathlib import Path
import sqlite3

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    genres TEXT NOT NULL DEFAULT '[]',
    cast TEXT NOT NULL DEFAULT '[]',
    auth_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS library (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    movie_id INTEGER NOT NULL,
    saved INTEGER NOT NULL DEFAULT 0 CHECK (saved IN (0, 1)),
    watched INTEGER NOT NULL DEFAULT 0 CHECK (watched IN (0, 1)),
    rating INTEGER CHECK (rating BETWEEN 1 AND 10),
    updated_at INTEGER NOT NULL DEFAULT (unixepoch()),
    PRIMARY KEY (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS password_resets (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    challenge TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL,
    sent_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS rate_limits (
    bucket TEXT NOT NULL,
    window INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (bucket, window)
);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    movie_id INTEGER NOT NULL, event TEXT NOT NULL, value INTEGER, model TEXT NOT NULL,
    created_at INTEGER NOT NULL DEFAULT (unixepoch())
);
"""


def connect(path):
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def read_catalog(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def initialize(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as conn:
        conn.executescript(SCHEMA)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for table, column, definition in [
                ("users", "recovery_hash", "TEXT"),
                ("users", "languages", "TEXT NOT NULL DEFAULT '[]'"),
                ("library", "dismissed", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

            schema = conn.execute("SELECT sql FROM sqlite_master WHERE name='library'").fetchone()[0]
            if "rating BETWEEN 1 AND 5" in schema:
                conn.execute("ALTER TABLE library RENAME TO library_five_star")
                library_schema = schema.replace("rating BETWEEN 1 AND 5", "rating BETWEEN 1 AND 10")
                conn.execute(library_schema)
                conn.execute("""
                    INSERT INTO library(user_id,movie_id,saved,watched,rating,updated_at,dismissed)
                    SELECT user_id,movie_id,saved,CASE WHEN rating IS NULL THEN watched ELSE 1 END,
                           rating*2,updated_at,dismissed FROM library_five_star
                """)
                conn.execute("UPDATE activity SET value=value*2 WHERE event='rating'")
                conn.execute("DROP TABLE library_five_star")


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_error=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()
