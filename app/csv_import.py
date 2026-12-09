import csv
import io
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple


class UploadError(ValueError):
    def __init__(self, message, filename=None):
        if filename is not None:
            message = f"Файл «{filename[:160]}» отклонён. {message}"
        super().__init__(message)


class Reading(NamedTuple):
    timestamp: str
    consumption_kwh: float
    line: int


@dataclass(frozen=True)
class ValidatedUpload:
    filename: str
    content: bytes
    readings: list[Reading]
    total_kwh: float


def validate_batch(files, limit):
    uploads = []
    hours = {}
    for file in files:
        content = file.read()
        try:
            readings = parse_csv(content, limit)
        except UploadError as error:
            raise UploadError(str(error), file.filename) from error
        for reading in readings:
            previous = hours.get(reading.timestamp)
            if previous is not None:
                previous_name, previous_line = previous
                raise UploadError(
                    f"Строка {reading.line}: повтор часа {reading.timestamp} в пакете. "
                    f"Этот час есть в файле «{previous_name[:160]}», строка {previous_line}.",
                    file.filename,
                )
            hours[reading.timestamp] = (file.filename, reading.line)
        try:
            total = math.fsum(reading.consumption_kwh for reading in readings)
        except OverflowError as error:
            raise UploadError(
                "Суммарное потребление превышает допустимый числовой диапазон.", file.filename
            ) from error
        uploads.append(ValidatedUpload(file.filename, content, readings, total))
    return uploads


HOUR = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:00:00")
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def parse_csv(content, limit):
    try:
        source = io.StringIO(content.decode("utf-8-sig"), newline="")
    except UnicodeDecodeError as error:
        raise UploadError("Сохраните CSV в кодировке UTF-8.") from error

    reader = csv.reader(source, strict=True)
    readings = []
    hours = set()
    try:
        if next(reader, None) != ["timestamp", "consumption_kwh"]:
            raise UploadError("Строка 1: ожидается заголовок timestamp,consumption_kwh.")
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if len(row) != 2:
                raise UploadError(f"Строка {line}: ожидаются два поля.")
            timestamp, value = row
            try:
                if not HOUR.fullmatch(timestamp):
                    raise ValueError
                datetime.fromisoformat(timestamp)
            except ValueError as error:
                raise UploadError(
                    f"Строка {line}: укажите существующий час UTC в формате YYYY-MM-DD HH:00:00."
                ) from error
            number = float(value) if NUMBER.fullmatch(value) else math.nan
            if not math.isfinite(number) or number < 0:
                raise UploadError(f"Строка {line}: ожидается конечное неотрицательное число.")
            if timestamp in hours:
                raise UploadError(f"Строка {line}: повтор часа {timestamp}.")
            if len(readings) == limit:
                raise UploadError(f"Строка {line}: превышен лимит {limit} измерений.")
            hours.add(timestamp)
            readings.append(Reading(timestamp, number, line))
    except csv.Error as error:
        raise UploadError(f"Строка {reader.line_num}: неверная структура CSV.") from error
    if not readings:
        raise UploadError("CSV должен содержать хотя бы одно измерение.")
    return readings
