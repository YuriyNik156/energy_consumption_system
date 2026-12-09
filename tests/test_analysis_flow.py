from html import unescape
from io import BytesIO
from pathlib import Path
import re

import pytest
from PIL import Image

from app import routes, storage
from test_daily_flow import app, client, post_file


@pytest.fixture
def calendar(client):
    content = Path(__file__).with_name("fixtures").joinpath("calendar.csv").read_bytes()
    assert "Файл загружен." in post_file(client, content, "calendar.csv")
    return client


@pytest.mark.parametrize(("detail", "intervals"), [
    ("hour", [("2026-01-31 00:00", "2,00", "1 из 1"), ("2026-01-31 01:00", "0,00", "1 из 1"),
              ("2026-02-01 23:00", "3,00", "1 из 1"), ("2026-02-02 00:00", "4,00", "1 из 1")]),
    ("day", [("2026-01-31", "2,00", "2 из 24"), ("2026-02-01", "3,00", "1 из 24"),
             ("2026-02-02", "4,00", "1 из 24")]),
    ("week", [("2026-01-26", "5,00", "3 из 48"), ("2026-02-02", "4,00", "1 из 24")]),
    ("month", [("2026-01", "2,00", "2 из 24"), ("2026-02", "7,00", "2 из 48")]),
])
def test_detail_boundaries_and_coverage(calendar, detail, intervals):
    response = calendar.get(f"/?start=2026-01-31&end=2026-02-02&detail={detail}")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "<dd>9,00 кВт⋅ч</dd>" in page
    assert "<dd>4 из 72 часов</dd>" in page
    assert "data:image/png;base64,iVBOR" in page
    for label, total, coverage in intervals:
        assert f"<tr><td>{label}</td><td>{total}</td><td>{coverage} часов</td></tr>" in page
    if detail == "hour":
        assert "<td>2026-01-31 02:00</td>" not in page


def test_hourly_limit(calendar):
    url = "/?start=2026-01-31&detail=hour&end="
    accepted = calendar.get(url + "2026-03-02")
    assert accepted.status_code == 200
    assert "<dd>7 из 744 часов</dd>" in accepted.get_data(as_text=True)
    rejected = calendar.get(url + "2026-03-03")
    assert rejected.status_code == 400
    assert "до 31 дня включительно" in rejected.get_data(as_text=True)


def compare(client, start, end, start_b, end_b, detail="day"):
    return client.get("/", query_string={
        "mode": "compare", "start": start, "end": end,
        "start_b": start_b, "end_b": end_b, "detail": detail,
    })


@pytest.mark.parametrize(("end_b", "coverage", "duration_b", "difference"), [
    ("2026-02-01", "1 из 24 часов", "1", "1,00 кВт⋅ч (50,00 %)"),
    ("2026-02-02", "2 из 48 часов", "2", "5,00 кВт⋅ч (250,00 %)"),
])
def test_comparison_with_unequal_coverage(calendar, end_b, coverage, duration_b, difference):
    response = compare(calendar, "2026-01-31", "2026-01-31", "2026-02-01", end_b, "week")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Период A · 2026-01-31 — 2026-01-31" in page
    assert f"Период B · 2026-02-01 — {end_b}" in page
    assert "<dd>2 из 24 часов</dd>" in page
    assert f"<dd>{coverage}</dd>" in page
    assert f"<dd>{duration_b} дн.</dd>" in page
    assert difference in " ".join(page.split())
    assert page.count("data:image/png;base64,iVBOR") == 2


def test_empty_period_and_measured_zero_in_comparison(calendar):
    page = compare(calendar, "2026-02-04", "2026-02-04", "2026-02-02", "2026-02-02").get_data(as_text=True)
    assert "<dd>0,00 кВт⋅ч</dd>" in page
    assert "<dd>1 из 24 часов</dd>" in page
    delta = page.split("<h3>Разница B − A</h3>")[1].split("</p>")[0]
    assert "4,00 кВт⋅ч" in delta and "%" not in delta
    for first, second in [("2026-02-05", "2026-02-04"), ("2026-02-04", "2026-02-05")]:
        page = compare(calendar, first, first, second, second).get_data(as_text=True)
        assert "Нет данных за выбранные даты." in page
        assert "<dd>0 из 24 часов</dd>" in page
        assert "<dd>Недоступна</dd>" in page and "<dd>Недоступно</dd>" in page
        assert "<p>Недоступна" in page.split("<h3>Разница B − A</h3>")[1]


def test_hourly_limit_applies_to_each_period(calendar):
    response = compare(calendar, "2026-01-31", "2026-03-02", "2026-01-31", "2026-03-02", "hour")
    assert response.status_code == 200
    rejected = compare(calendar, "2026-01-31", "2026-03-02", "2026-01-31", "2026-03-03", "hour")
    assert rejected.status_code == 400
    assert "Период B. Почасовой график доступен" in rejected.get_data(as_text=True)


def report_url(response, format):
    page = response.get_data(as_text=True)
    return unescape(re.search(rf'href="([^"]+)">Скачать {format.upper()}</a>', page)[1])


@pytest.mark.parametrize("mode", ["single", "compare"])
def test_reports_use_screen_filters_and_summary(calendar, mode, monkeypatch):
    original_render = routes.render_report
    calls = []

    def capture(results, detail, comparison, format):
        assert not storage.get_db().in_transaction
        calls.append((detail, [summary.total for _, summary in results], comparison))
        return original_render(results, detail, comparison, format)

    monkeypatch.setattr(routes, "render_report", capture)
    screen = (calendar.get("/?start=2026-01-31&end=2026-02-01&detail=week") if mode == "single"
              else compare(calendar, "2026-01-31", "2026-02-01", "2026-02-02", "2026-02-02", "week"))
    pdf = calendar.get(report_url(screen, "pdf"))
    png = calendar.get(report_url(screen, "png"))
    for format, response, mimetype in [("pdf", pdf, "application/pdf"), ("png", png, "image/png")]:
        assert response.status_code == 200
        assert response.mimetype == mimetype
        assert response.headers["Cache-Control"] == "no-store"
        assert f"attachment; filename=energy-report.{format}" == response.headers["Content-Disposition"]
    assert pdf.data.startswith(b"%PDF-") and pdf.data.rstrip().endswith(b"%%EOF")
    with Image.open(BytesIO(png.data)) as image:
        assert image.format == "PNG"
        image.load()
    expected = ("week", [5.0], None) if mode == "single" else ("week", [5.0, 4.0], (-1.0, -20))
    assert calls == [expected, expected]


def test_report_revision_is_session_bound_and_invalidated_only_by_committed_upload(app, calendar, monkeypatch):
    link = report_url(calendar.get("/"), "pdf")
    other = app.test_client()
    other.get("/")
    assert other.get(link).status_code == 403
    assert "Файл загружен." in post_file(other)
    assert "уже загружен" in post_file(
        calendar, b"timestamp,consumption_kwh\n2026-01-31 00:00:00,6\n", "duplicate.csv"
    )
    assert calendar.get(link).status_code == 200
    assert "Файл загружен." in post_file(calendar)

    original_revision = storage.revision
    revision_seen = []

    def revision_in_snapshot(owner):
        assert storage.get_db().in_transaction
        revision_seen.append(original_revision(owner))
        return revision_seen[-1]

    monkeypatch.setattr(storage, "revision", revision_in_snapshot)
    outdated = calendar.get(link)
    assert outdated.status_code == 409
    assert outdated.headers["Cache-Control"] == "no-store"
    assert "Обновите экран перед скачиванием" in outdated.get_data(as_text=True)
    assert len(revision_seen) == 1
    fresh = report_url(calendar.get("/"), "pdf")
    original_read = storage.readings_in_range

    def read_in_snapshot(*args):
        assert storage.get_db().in_transaction
        assert len(revision_seen) == 3
        return original_read(*args)

    monkeypatch.setattr(storage, "readings_in_range", read_in_snapshot)
    assert calendar.get(fresh).status_code == 200
