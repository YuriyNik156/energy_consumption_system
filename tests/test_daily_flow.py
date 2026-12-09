import io
import sqlite3
from pathlib import Path

import pytest

from app import create_app
from app import routes, storage


CONTROL = (Path(__file__).parent / "fixtures" / "control.csv").read_bytes()
HEADER = b"timestamp,consumption_kwh\n"
PERIOD = "/?start=2026-01-05&end=2026-01-06"
FIRST_DAY = "/?start=2026-01-05&end=2026-01-05"
EARLY = ("early.csv", HEADER + b"2026-01-07 00:00:00,1.25\n")
LATE = ("late.csv", HEADER + b"2026-01-07 01:00:00,2.75\n")
JAN_7 = "/?start=2026-01-07&end=2026-01-07"


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "DATA_DIR": tmp_path, "SECRET_KEY": "test-key"})


@pytest.fixture
def client(app):
    client = app.test_client()
    client.get("/")
    return client


def post_file(client, content=CONTROL, name="control.csv"):
    return post_batch(client, [(name, content)])


def send_batch(client, files):
    with client.session_transaction() as session:
        token = session["csrf_token"]
    return client.post(
        "/upload",
        data={"file": [(io.BytesIO(content), name) for name, content in files], "csrf_token": token},
    )


def post_batch(client, files):
    response = send_batch(client, files)
    assert response.status_code == 303
    return client.get(response.location).get_data(as_text=True)


def test_control_upload_history_and_chart(app, client, monkeypatch):
    rendered = []
    real_render = routes.render_chart

    def capture_chart(summary, period, detail):
        rendered.append({date: total for date, total, _, _ in summary.intervals(period, detail)})
        return real_render(summary, period, detail)

    monkeypatch.setattr(routes, "render_chart", capture_chart)
    page = post_file(client)
    assert "Файл загружен." in page
    assert "<td>control.csv</td>" in page
    assert "<td>5</td>" in page
    assert "<td>18,00</td>" in page
    assert "data:image/png;base64,iVBOR" in page
    assert rendered[-1] == {"2026-01-05": 8.0, "2026-01-06": 10.0}
    assert "<td>control.csv</td>" in client.get(PERIOD).get_data(as_text=True)

    page = client.get(FIRST_DAY).get_data(as_text=True)
    assert rendered[-1] == {"2026-01-05": 8.0}
    assert "<dd>8,00 кВт⋅ч</dd>" in page
    assert "<dd>4 из 24 часов</dd>" in page
    assert "<dd>2,00 кВт⋅ч</dd>" in page
    assert "<td>10,00</td>" not in page

    with client.session_transaction() as session:
        owner = session["owner"]
    with app.app_context():
        db = storage.get_db()
        upload = db.execute("SELECT * FROM uploads").fetchone()
        assert upload["session_id"] == owner
        assert upload["row_count"] == 5
        assert upload["total_kwh"] == 18
        assert (storage.originals_dir() / upload["stored_name"]).read_bytes() == CONTROL
        assert db.execute("SELECT COUNT(*) FROM readings WHERE session_id = ?", (owner,)).fetchone()[0] == 5


def test_session_isolation_and_period_without_measurements(app, client):
    post_file(client)
    other = app.test_client()
    page = other.get(PERIOD).get_data(as_text=True)
    assert "control.csv" not in page
    assert "Нет данных за выбранные даты." in page
    assert "<dd>0 из 48 часов</dd>" in page
    assert "<dd>Недоступна</dd>" in page
    assert "<dd>Недоступно</dd>" in page
    assert "data:image/png" not in page
    assert "Файл загружен." in post_file(other)
    empty_day = client.get("/?start=2026-01-07&end=2026-01-07").get_data(as_text=True)
    assert "<dd>0 из 24 часов</dd>" in empty_day
    assert "Нет данных за выбранные даты." in empty_day


@pytest.mark.parametrize(("content", "message"), [
    (b"wrong,header\n", "Строка 1"),
    (HEADER, "хотя бы одно измерение"),
    (HEADER + b"2026-01-05 03:30:00,1\n", "существующий час UTC"),
    (HEADER + b"2026-02-30 03:00:00,1\n", "существующий час UTC"),
    (HEADER + b"2026-01-05 03:00:00,NaN\n", "конечное неотрицательное"),
    (HEADER + b"2026-01-05 03:00:00,-1\n", "конечное неотрицательное"),
    (HEADER + b"2026-01-05 03:00:00,\n", "конечное неотрицательное"),
    (HEADER + b"2026-01-07 03:00:00,1\n2026-01-07 03:00:00,2\n", "повтор часа"),
    (HEADER + b"2026-01-07 03:00:00,1\n2026-01-05 03:00:00,2\n", "уже загружен"),
])
def test_rejected_upload_keeps_previous_data(app, client, content, message):
    post_file(client)
    page = post_file(client, content, "invalid.csv")
    assert "Файл «invalid.csv» отклонён." in page
    assert message in page
    assert page.count("<td>control.csv</td>") == 1
    assert "<td>invalid.csv</td>" not in page
    with app.app_context():
        assert storage.get_db().execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 5
        assert len(list(storage.originals_dir().iterdir())) == 1


def test_utf8_bom_and_measured_zero(client):
    content = b"\xef\xbb\xbf" + HEADER + b"2026-01-05 01:00:00,0\n"
    page = post_file(client, content)
    assert "<dd>1 из 24 часов</dd>" in page
    assert page.count("<dd>0,00 кВт⋅ч</dd>") == 2
    assert "data:image/png;base64,iVBOR" in page


def test_write_failure_rolls_back(app, client, monkeypatch):
    post_file(client)

    def fail_move(self, target):
        raise OSError("injected move failure")

    monkeypatch.setattr(Path, "replace", fail_move)
    page = post_file(client, HEADER + b"2026-01-07 00:00:00,3\n", "later.csv")
    assert "Не удалось сохранить файл." in page
    assert "<td>later.csv</td>" not in page
    with app.app_context():
        assert storage.get_db().execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 5
        assert len(list(storage.originals_dir().iterdir())) == 1


def test_csrf_and_upload_limits(app, client):
    response = client.post("/upload", data={"file": (io.BytesIO(CONTROL), "control.csv")})
    assert "Обновите страницу" in client.get(response.location).get_data(as_text=True)
    app.config["MAX_READINGS"] = 5
    post_file(client)
    page = post_file(client, HEADER + b"2026-01-07 00:00:00,3\n", "later.csv")
    assert "В сессии можно хранить до 5 измерений." in page
    with client.session_transaction() as session:
        token = session["csrf_token"]
    response = client.post(
        "/upload", data={
            "file": (io.BytesIO(b"x" * (5 * 1024 * 1024)), "large.csv"), "csrf_token": token,
        }
    )
    assert response.status_code == 413
    assert "<td>control.csv</td>" in client.get(PERIOD).get_data(as_text=True)


def test_reversed_dates(client):
    response = client.get("/?start=2026-01-06&end=2026-01-05")
    assert response.status_code == 400
    assert "Дата окончания должна быть не раньше начала." in response.get_data(as_text=True)


def stored_batch_state(app):
    with app.app_context():
        db = storage.get_db()
        uploads = {
            row["original_name"]: (row["stored_name"], row["row_count"], row["total_kwh"])
            for row in db.execute("SELECT * FROM uploads ORDER BY id")
        }
        readings = [tuple(row) for row in db.execute("SELECT * FROM readings ORDER BY timestamp")]
        originals = {path.name: path.read_bytes() for path in storage.originals_dir().iterdir()}
    return uploads, readings, originals


def test_batch_reverse_order_combines_data_and_keeps_single_upload(app, client):
    post_file(client)
    page = post_batch(client, [LATE, EARLY])
    assert "Загружено файлов: 2." in page
    assert all(page.count(f"<td>{name}</td>") == 1 for name in ("control.csv", "early.csv", "late.csv"))
    page = client.get(JAN_7).get_data(as_text=True)
    assert "<dd>4,00 кВт⋅ч</dd>" in page
    assert "<dd>2 из 24 часов</dd>" in page
    assert "<dd>2,00 кВт⋅ч</dd>" in page
    assert "<tr><td>2026-01-07</td><td>4,00</td><td>2 из 24 часов</td></tr>" in page
    assert "data:image/png;base64,iVBOR" in page
    assert "<dd>8,00 кВт⋅ч</dd>" in client.get(FIRST_DAY).get_data(as_text=True)

    uploads, readings, originals = stored_batch_state(app)
    assert len(uploads) == len(originals) == 3
    assert len(readings) == 7
    for (name, content), total in zip([EARLY, LATE], [1.25, 2.75]):
        stored_name, count, file_total = uploads[name]
        assert (count, file_total) == (1, total)
        assert originals[stored_name] == content

    other = app.test_client()
    page = other.get(JAN_7).get_data(as_text=True)
    assert "В этой сессии пока нет загрузок." in page
    assert "Нет данных за выбранные даты." in page
    assert "data:image/png" not in page
    assert "Загружено файлов: 2." in post_batch(other, [EARLY, LATE])
    assert "<dd>4,00 кВт⋅ч</dd>" in other.get(JAN_7).get_data(as_text=True)
    assert "<td>control.csv</td>" not in other.get("/").get_data(as_text=True)


@pytest.mark.parametrize(("second", "messages"), [
    (("invalid.csv", HEADER + b"2026-01-07 01:00:00,-1\n"),
     ("Файл «invalid.csv» отклонён.", "Строка 2", "неотрицательное число")),
    (("duplicate.csv", EARLY[1]),
     ("Файл «duplicate.csv» отклонён.", "Строка 2", "повтор часа", "«early.csv», строка 2")),
    (("existing.csv", HEADER + b"2026-01-05 01:00:00,2\n"),
     ("Файл «existing.csv» отклонён.", "Строка 2", "уже загружен")),
], ids=["invalid-second-file", "duplicate-within-batch", "duplicate-with-history"])
def test_rejected_batch_leaves_no_files_or_records(app, client, second, messages):
    post_file(client)
    before = stored_batch_state(app)
    page = post_batch(client, [EARLY, second])
    assert all(message in page for message in messages)
    assert "<td>control.csv</td>" in page
    assert "<td>early.csv</td>" not in page
    assert f"<td>{second[0]}</td>" not in page
    assert stored_batch_state(app) == before


def test_second_move_failure_rolls_back_whole_batch(app, client, monkeypatch):
    post_file(client)
    before = stored_batch_state(app)
    original_replace = Path.replace
    moved = []

    def fail_second_move(source, target):
        if moved:
            assert moved[0].read_bytes() == EARLY[1]
            raise OSError("injected second move failure")
        result = original_replace(source, target)
        moved.append(result)
        return result

    monkeypatch.setattr(Path, "replace", fail_second_move)
    page = post_batch(client, [EARLY, LATE])
    assert "Файл «late.csv» отклонён. Не удалось сохранить файл." in page
    assert "<td>early.csv</td>" not in page
    assert "<td>late.csv</td>" not in page
    assert len(moved) == 1 and not moved[0].exists()
    assert stored_batch_state(app) == before


@pytest.mark.parametrize("commit_succeeded", [False, True])
def test_commit_error_reconciles_originals(app, client, monkeypatch, commit_succeeded):
    post_file(client)
    before = stored_batch_state(app)
    original_connect = sqlite3.connect

    class UncertainCommit(sqlite3.Connection):
        def commit(self):
            if commit_succeeded:
                super().commit()
            raise sqlite3.OperationalError("injected error during commit")

    def connect(*args, **kwargs):
        return original_connect(*args, factory=UncertainCommit, **kwargs)

    monkeypatch.setattr(storage.sqlite3, "connect", connect)
    page = post_batch(client, [EARLY, LATE])
    if commit_succeeded:
        assert "Загружено файлов: 2." in page
        uploads, readings, originals = stored_batch_state(app)
        assert len(readings) == 7
        assert len(uploads) == len(originals) == 3
        assert originals[uploads["early.csv"][0]] == EARLY[1]
        assert originals[uploads["late.csv"][0]] == LATE[1]
    else:
        assert "Не удалось сохранить файл." in page
        assert stored_batch_state(app) == before


def test_batch_file_count_and_session_limit(app, client):
    post_file(client)
    before = stored_batch_state(app)
    files = [
        (f"part-{hour}.csv", HEADER + f"2026-01-07 {hour:02}:00:00,1\n".encode("ascii"))
        for hour in range(6)
    ]
    assert "Выберите от 1 до 5 CSV-файлов." in post_batch(client, [])
    assert "Выберите от 1 до 5 CSV-файлов." in post_batch(client, files)
    assert stored_batch_state(app) == before

    app.config["MAX_READINGS"] = 6
    assert "В сессии можно хранить до 6 измерений." in post_batch(client, [EARLY, LATE])
    assert stored_batch_state(app) == before
    app.config["MAX_READINGS"] = 10
    assert "Загружено файлов: 5." in post_batch(client, files[:5])
    assert len(stored_batch_state(app)[1]) == 10


def test_batch_http_body_limit_is_shared(app, client):
    post_file(client)
    before = stored_batch_state(app)
    half_limit = b"x" * (app.config["MAX_CONTENT_LENGTH"] // 2)
    response = send_batch(client, [("part-1.csv", half_limit), ("part-2.csv", half_limit)])
    assert response.status_code == 413
    assert stored_batch_state(app) == before
