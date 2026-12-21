"""Fetches the home sensors' last two days from the sensor-log API on the
Raspberry Pi. It blocks, so it runs on a worker thread.

`GET /readings?bucket=` averages the readings per interval, and `GET /latest`
gives each sensor's newest one.
"""

import time
from dataclasses import dataclass
from typing import Any

from .forecast import get_json

FIELDS = ("temperature", "humidity")
HISTORY_HOURS = 48
BUCKET_MIN = 10
MAX_ROWS = 10_000

type Point = tuple[float, float]  # Unix time, value


@dataclass(frozen=True)
class Sensor:
    name: str
    history: dict[str, list[Point]]  # by field, oldest first; the last point is the newest reading


def fetch_sensors(url: str) -> list[Sensor]:
    url = url.rstrip("/")
    latest = get_json(f"{url}/latest")["sensors"]
    since = int(time.time()) - HISTORY_HOURS * 3600
    params = {"from": since, "bucket": f"{BUCKET_MIN}m", "limit": MAX_ROWS}
    rows = get_json(f"{url}/readings", params)["readings"]
    # By name, so a sensor keeps its colour whichever reported last.
    return [_sensor(newest, rows) for newest in sorted(latest, key=lambda row: row["sensor"])]


def _sensor(newest: dict[str, Any], rows: list[dict[str, Any]]) -> Sensor:
    name = newest["sensor"]
    history: dict[str, list[Point]] = {}
    for field in FIELDS:
        # A bucket's time is its start; its average belongs in the middle.
        points = [
            (row["ts"] + BUCKET_MIN * 30, row[field])
            for row in rows
            if row["sensor"] == name and row[field] is not None
        ]
        if newest[field] is not None:
            points = [point for point in points if point[0] < newest["ts"]]
            points.append((newest["ts"], newest[field]))
        history[field] = points
    return Sensor(name, history)
