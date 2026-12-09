import math
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from flask import current_app, g

from .csv_import import UploadError


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATA_DIR"] / "energy.sqlite3")
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def originals_dir():
    return current_app.config["DATA_DIR"] / "originals"


def init_app(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        originals_dir().mkdir(parents=True, exist_ok=True)
        get_db().executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))


def history(session_id):
    return get_db().execute(
        """SELECT original_name, created_at, row_count, total_kwh
           FROM uploads WHERE session_id = ? ORDER BY id DESC""",
        (session_id,),
    ).fetchall()


def date_bounds(session_id):
    row = get_db().execute(
        "SELECT MIN(timestamp), MAX(timestamp) FROM readings WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    return tuple(value[:10] if value else "" for value in row)


@contextmanager
def read_snapshot():
    db = get_db()
    db.execute("BEGIN")
    try:
        yield
    finally:
        db.rollback()


def revision(session_id):
    return get_db().execute(
        "SELECT COALESCE(MAX(id), 0) FROM uploads WHERE session_id = ?", (session_id,)
    ).fetchone()[0]


def readings_in_range(session_id, start, stop):
    return get_db().execute(
        """SELECT timestamp, consumption_kwh FROM readings
           WHERE session_id = ? AND timestamp >= ? AND timestamp < ? ORDER BY timestamp""",
        (session_id, start, stop),
    ).fetchall()


def save_uploads(session_id, uploads):
    db = get_db()
    directory = originals_dir()
    limit = current_app.config["MAX_READINGS"]
    prepared = []
    moved = []
    commit_started = False
    try:
        for upload in uploads:
            final = directory / f"{uuid4().hex}.csv"
            staged = final.with_suffix(".part")
            try:
                with staged.open("xb") as output:
                    prepared.append((upload, staged, final))
                    output.write(upload.content)
            except OSError as error:
                raise UploadError("Не удалось сохранить файл.", upload.filename) from error

        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT timestamp FROM readings WHERE session_id = ?", (session_id,)
        ).fetchall()
        hours = {row["timestamp"] for row in existing}
        for upload in uploads:
            for reading in upload.readings:
                if reading.timestamp in hours:
                    raise UploadError(
                        f"Строка {reading.line}: час {reading.timestamp} уже загружен.", upload.filename
                    )
        if len(hours) + sum(len(upload.readings) for upload in uploads) > limit:
            raise UploadError(f"В сессии можно хранить до {limit} измерений.")
        previous = db.execute(
            "SELECT COALESCE(SUM(total_kwh), 0.0) FROM uploads WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
        try:
            total = math.fsum([previous, *(upload.total_kwh for upload in uploads)])
            if not math.isfinite(total):
                raise OverflowError
        except OverflowError as error:
            raise UploadError("Суммарное потребление превышает допустимый числовой диапазон.") from error

        db.execute("INSERT OR IGNORE INTO sessions (id) VALUES (?)", (session_id,))
        for upload, _, final in prepared:
            upload_id = db.execute(
                """INSERT INTO uploads (session_id, original_name, stored_name, row_count, total_kwh)
                   VALUES (?, ?, ?, ?, ?)""",
                (session_id, upload.filename, final.name, len(upload.readings), upload.total_kwh),
            ).lastrowid
            db.executemany(
                """INSERT INTO readings (session_id, timestamp, consumption_kwh, upload_id)
                   VALUES (?, ?, ?, ?)""",
                ((session_id, row.timestamp, row.consumption_kwh, upload_id) for row in upload.readings),
            )
        for upload, staged, final in prepared:
            try:
                staged.replace(final)
            except OSError as error:
                raise UploadError("Не удалось сохранить файл.", upload.filename) from error
            moved.append(final)
        commit_started = True
        db.commit()
    except (UploadError, OSError, sqlite3.Error):
        db.rollback()
        saved = set()
        if commit_started:
            # After rollback, only committed rows can reference these files.
            for final in moved:
                if db.execute(
                    "SELECT 1 FROM uploads WHERE session_id = ? AND stored_name = ?",
                    (session_id, final.name),
                ).fetchone():
                    saved.add(final)
            if len(saved) == len(uploads):
                return
        for _, staged, _ in prepared:
            staged.unlink(missing_ok=True)
        for final in moved:
            if final not in saved:
                final.unlink(missing_ok=True)
        raise
