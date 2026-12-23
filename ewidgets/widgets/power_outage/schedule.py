"""Reads a queue's power-outage schedule from Zakarpattiaoblenergo's own outage
service. Everything here blocks, so it runs on a worker thread.

The utility publishes the schedule only as a picture: a table with a row per
sub-queue (1-1, 1-2, … 6-2) and a column per hour, where outages are filled
with the queue's colour, to the quarter hour, and the rest is white. Its API
names the current pictures:

    GET {API}/api/options?option_key=pw_gpv_image_today     value: "/media/…/<uniqid>_GPV.png"
    GET {API}/api/options?option_key=pw_gpv_image_tomorrow  value: "" until published

The table's lines are found in the picture and the queue's row is sampled at
every quarter hour, so a small change to the picture's size or margins does no
harm. Times are Kyiv time.

Only the title drawn in a picture says which day it's for. Its file name is a
PHP uniqid, though, which holds the time it was made: one made in the evening
is the next day's schedule, one made earlier is that day's. The "today" slot
switches to the next day around 23:00, so the rest of today is carried over
from the previous schedule.

The queue is [power] queue= in ewidgets.conf (3.2 by default). Ported from the
kitchen assistant's src/server/power.ts.
"""

import json
import re
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from itertools import groupby, pairwise
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from gi.repository import GdkPixbuf, Gio, GLib

from ... import config

API = "https://api-outage-zakarpat-energy.inneti.net"
DEFAULT_QUEUE = "3.2"
HTTP_TIMEOUT_S = 15
SCHEDULE_TZ = ZoneInfo("Europe/Kyiv")
# A picture made at or after this Kyiv hour is the next day's schedule.
NEXT_DAY_FROM_HOUR = 18
CACHE_PATH = Path(GLib.get_user_cache_dir()) / "ewidgets" / "power.json"


@dataclass
class Interval:
    start: float  # Unix time
    end: float  # Unix time, exclusive
    on: bool


@dataclass
class Schedule:
    queue: str
    intervals: list[Interval]  # today, plus tomorrow once published, in time order
    fetched_at: float


def _queue() -> str:
    queue = config.get_string("power", "queue", DEFAULT_QUEUE).strip()
    if not re.fullmatch(r"[1-6]\.[12]", queue):
        raise ValueError(f"[power] queue= must look like 3.2 (1.1 … 6.2), not {queue!r}")
    return queue


# Fetching


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "ewidgets"})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
        return response.read()


def _picture_in(slot: str) -> tuple[str, date] | None:
    """The URL of the picture in a slot ("today" or "tomorrow") and the day
    it's for, or None if the slot is empty."""
    body: Any = json.loads(_get(f"{API}/api/options?option_key=pw_gpv_image_{slot}"))
    # The server caches responses without regard to Accept, so this is JSON-LD
    # or a plain list, whichever the last client to miss the cache asked for.
    options = body.get("hydra:member") if isinstance(body, dict) else body
    if not options:
        raise ValueError(f"no {slot} option in the API response")
    path = (options[0].get("value") or "").strip()
    if not path:
        return None
    # A uniqid is 8 hex digits of Unix seconds, then 5 of microseconds.
    if uniqid := re.search(r"/([0-9a-f]{8})[0-9a-f]{5}[^/]*$", path):
        made = datetime.fromtimestamp(int(uniqid[1], 16), SCHEDULE_TZ)
    else:  # when the slot was last updated
        made = datetime.fromisoformat(options[0]["date"]).astimezone(SCHEDULE_TZ)
    day = made.date() + timedelta(days=made.hour >= NEXT_DAY_FROM_HOUR)
    return urljoin(API, path), day


# Reading the picture


class _Picture:
    def __init__(self, png: bytes) -> None:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(png))
        pixbuf = GdkPixbuf.Pixbuf.new_from_stream(stream, None)
        if not pixbuf:
            raise ValueError("couldn't decode the schedule picture")
        self.width = pixbuf.get_width()
        self.height = pixbuf.get_height()
        self._stride = pixbuf.get_rowstride()
        self._channels = pixbuf.get_n_channels()
        self._pixels = pixbuf.get_pixels()

    def pixel(self, x: float, y: float) -> tuple[int, int, int]:
        i = int(y) * self._stride + int(x) * self._channels
        return self._pixels[i], self._pixels[i + 1], self._pixels[i + 2]

    def lines_across(self, y: float) -> list[float]:
        """Where the dark lines crossed by the row of pixels at `y` are."""
        return _dark_runs([self.pixel(x, y) for x in range(self.width)])

    def lines_down(self, x: float) -> list[float]:
        """Where the dark lines crossed by the column of pixels at `x` are."""
        return _dark_runs([self.pixel(x, y) for y in range(self.height)])


def _dark_runs(pixels: list[tuple[int, int, int]]) -> list[float]:
    """The centres of the runs of dark pixels."""
    centres = []
    for dark, run in groupby(range(len(pixels)), key=lambda i: sum(pixels[i]) < 200):
        if dark:
            indexes = list(run)
            centres.append((indexes[0] + indexes[-1]) / 2)
    return centres


def _hour_lines(picture: _Picture) -> list[float]:
    """The 25 hour lines (00:00 … 24:00): the last 25 evenly spaced lines."""
    # Well below the header, at a few heights: one may run along a border.
    for height in (0.6, 0.75, 0.9):
        lines = picture.lines_across(picture.height * height)
        for i in range(len(lines) - 25, -1, -1):
            run = lines[i : i + 25]
            step = (run[-1] - run[0]) / 24
            if step >= 20 and all(abs(x - (run[0] + k * step)) <= step * 0.1 for k, x in enumerate(run)):
                return run
    raise ValueError("no hour grid found in the schedule picture")


def _queue_rows(picture: _Picture, hours: list[float]) -> list[tuple[float, float]]:
    """The top and bottom of the 12 sub-queues' rows, 1-1 … 6-2."""
    # A quarter into the first hour: the header has a half-hour line in the middle.
    lines = picture.lines_down(hours[0] + (hours[1] - hours[0]) / 4)
    # The slivers between the borders that separate the queues aren't rows.
    rows = [(top, bottom) for top, bottom in pairwise(lines) if bottom - top > 12][-12:]
    heights = [bottom - top for top, bottom in rows]
    if len(rows) != 12 or any(abs(h - median(heights)) > median(heights) * 0.25 for h in heights):
        raise ValueError("the schedule picture doesn't have the 12 queue rows")
    return rows


def _read_queue(png: bytes, queue: str) -> list[bool]:
    """Whether the power is on in each quarter hour of the day (96 of them)."""
    picture = _Picture(png)
    hours = _hour_lines(picture)
    major, minor = map(int, queue.split("."))
    top, bottom = _queue_rows(picture, hours)[(major - 1) * 2 + minor - 1]
    quarters = []
    for hour, (left, right) in enumerate(pairwise(hours)):
        for quarter in range(4):
            colour = picture.pixel(left + (right - left) * (quarter + 0.5) / 4, (top + bottom) / 2)
            if max(colour) - min(colour) > 60:
                quarters.append(False)
            elif min(colour) > 200:
                quarters.append(True)
            else:
                raise ValueError(f"unexpected colour {colour} at {hour}:{quarter * 15:02} in the schedule picture")
    return quarters


# The schedule


def _kyiv_time(day: date, quarter: int) -> float:
    """Unix time of a quarter hour of `day`, Kyiv time; 96 is the next midnight."""
    days, quarter = divmod(quarter, 96)
    day += timedelta(days=days)
    return datetime(day.year, day.month, day.day, quarter // 4, quarter % 4 * 15, tzinfo=SCHEDULE_TZ).timestamp()


def _intervals(day: date, quarters: list[bool]) -> list[Interval]:
    intervals = []
    for on, run in groupby(range(len(quarters)), key=lambda q: quarters[q]):
        indexes = list(run)
        interval = Interval(_kyiv_time(day, indexes[0]), _kyiv_time(day, indexes[-1] + 1), on)
        if interval.end > interval.start:  # not in the hour skipped when the clocks change
            intervals.append(interval)
    return intervals


def fetch_schedule(previous: Schedule | None = None) -> Schedule:
    """The current schedule. Days that are no longer published are kept from `previous`."""
    queue = _queue()
    today = datetime.now(SCHEDULE_TZ).date()
    days: dict[date, list[Interval]] = {}
    if previous and previous.queue == queue:
        for interval in previous.intervals:
            days.setdefault(datetime.fromtimestamp(interval.start, SCHEDULE_TZ).date(), []).append(interval)

    current = _picture_in("today")
    if not current:
        raise ValueError("no schedule picture published for today")
    url, day = current
    days[day] = _intervals(day, _read_queue(_get(url), queue))

    # Tomorrow is a bonus: without it the card says the schedule ends at midnight.
    try:
        if following := _picture_in("tomorrow"):
            url, day = following
            day = max(day, today + timedelta(days=1))  # whenever it was made
            days[day] = _intervals(day, _read_queue(_get(url), queue))
    except Exception as e:  # noqa: BLE001 - today's schedule is still worth showing
        print(f"ewidgets: couldn't read tomorrow's power schedule: {e}")
    return Schedule(queue, [i for day in sorted(days) if day >= today for i in days[day]], time.time())


def load_cache() -> Schedule | None:
    try:
        data = json.loads(CACHE_PATH.read_text())
        return Schedule(data["queue"], [Interval(**i) for i in data["intervals"]], data["fetched_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cache(schedule: Schedule) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(asdict(schedule)))
    except OSError:
        pass
