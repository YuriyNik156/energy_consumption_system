import secrets
import sqlite3
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, session, url_for
from itsdangerous import BadData, URLSafeSerializer

from . import storage
from .analysis import DETAILS, DateRange, difference, summarize
from .csv_import import UploadError, validate_batch
from .reports import difference_label, format_kwh, period_title, render_chart, render_report, summary_metrics


bp = Blueprint("energy", __name__)
bp.add_app_template_filter(format_kwh, "kwh")
FILTER_DEFAULTS = {"start": "", "end": "", "detail": "day", "mode": "single", "start_b": "", "end_b": ""}
REPORT_TYPES = {"png": "image/png", "pdf": "application/pdf"}


@bp.after_request
def prevent_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.get("/")
def index():
    session_id = session.setdefault("owner", secrets.token_urlsafe(32))
    token = session.setdefault("csrf_token", secrets.token_urlsafe(32))
    error = comparison = revision = None
    results = []
    with storage.read_snapshot():
        start, end = storage.date_bounds(session_id)
        uploads = storage.history(session_id)
        filters = form_filters(start=start, end=end)
        if filters["start"] or filters["end"] or request.args:
            try:
                periods = parse_filters(filters)
            except ValueError as exc:
                error = str(exc)
            else:
                revision = revision_signer().dumps([session_id, storage.revision(session_id)])
                results = read_results(session_id, periods, filters["detail"])
                comparison = compare_results(results)
    charts = [
        render_chart(summary, period, filters["detail"]) if summary.measured_hours else None
        for period, summary in results
    ]
    return render_template(
        "index.html", token=token, uploads=uploads,
        filters=filters, details=DETAILS, results=results, charts=charts,
        comparison=comparison, error=error, revision=revision, report_types=REPORT_TYPES,
        summary_metrics=summary_metrics, period_title=period_title, difference_label=difference_label,
    ), 400 if error else 200


def form_filters(**defaults):
    defaults = FILTER_DEFAULTS | defaults
    return {key: request.args.get(key, value) for key, value in defaults.items()}


def parse_filters(filters):
    detail, mode = filters["detail"], filters["mode"]
    if detail not in DETAILS:
        raise ValueError("Выберите допустимую детализацию.")
    if mode not in ("single", "compare"):
        raise ValueError("Выберите один диапазон или сравнение.")
    periods = []
    for suffix in ("", "_b") if mode == "compare" else ("",):
        label = ("Период B. " if suffix else "Период A. ") if mode == "compare" else ""
        try:
            period = DateRange.from_form(filters["start" + suffix], filters["end" + suffix])
        except ValueError as exc:
            raise ValueError(label + "Укажите обе даты. Дата окончания должна быть не раньше начала.") from exc
        if detail == "hour" and period.expected_hours > 31 * 24:
            raise ValueError(label + "Почасовой график доступен для диапазона до 31 дня включительно.")
        periods.append(period)
    return periods


def read_results(session_id, periods, detail):
    return [
        (period, summarize(storage.readings_in_range(session_id, period.start_hour, period.stop_hour), period, detail))
        for period in periods
    ]


def compare_results(results):
    if len(results) == 2:
        return difference(results[0][1], results[1][1])
    return None


def revision_signer():
    return URLSafeSerializer(current_app.secret_key, salt="energy-report-revision")


@bp.get("/report.<format>")
def download_report(format):
    if format not in REPORT_TYPES:
        abort(404)
    owner = session.get("owner")
    if not owner:
        abort(403)
    try:
        signed_owner, expected_revision = revision_signer().loads(request.args.get("revision", ""))
    except BadData:
        abort(403)
    if signed_owner != owner:
        abort(403)
    filters = form_filters()
    try:
        periods = parse_filters(filters)
    except ValueError as exc:
        return render_template("report_error.html", error=str(exc), filters=filters), 400
    with storage.read_snapshot():
        if storage.revision(owner) != expected_revision:
            error = "Данные изменились. Обновите экран перед скачиванием."
            return render_template("report_error.html", error=error, filters=filters), 409
        results = read_results(owner, periods, filters["detail"])
    content = render_report(results, filters["detail"], compare_results(results), format)
    return send_file(BytesIO(content), mimetype=REPORT_TYPES[format], as_attachment=True,
                     download_name=f"energy-report.{format}")


@bp.post("/upload")
def upload():
    owner = session.get("owner")
    token = session.get("csrf_token", "")
    supplied = request.form.get("csrf_token", "").encode("utf-8")
    if not owner or not token or not secrets.compare_digest(token.encode("utf-8"), supplied):
        flash("Обновите страницу и отправьте форму снова.", "error")
        return redirect(url_for(".index"), code=303)

    files = request.files.getlist("file")
    if not 1 <= len(files) <= 5 or any(not file.filename for file in files):
        flash("Выберите от 1 до 5 CSV-файлов.", "error")
        return redirect(url_for(".index"), code=303)

    try:
        uploads = validate_batch(files, current_app.config["MAX_READINGS"])
        storage.save_uploads(owner, uploads)
    except UploadError as error:
        flash(str(error), "error")
    except (OSError, sqlite3.Error):
        current_app.logger.exception("Could not save upload")
        flash("Не удалось сохранить файл. Попробуйте снова.", "error")
    else:
        flash("Файл загружен." if len(uploads) == 1 else f"Загружено файлов: {len(uploads)}.", "success")
    return redirect(url_for(".index"), code=303)


@bp.app_errorhandler(413)
def upload_too_large(error):
    return render_template("too_large.html"), 413
