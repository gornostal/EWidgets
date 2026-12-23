"""The power-outage card: the schedule as rows, alternating between when the
power is on and when it's off. The row for now comes first, highlighted, with
how long until the power goes off or comes back. Tomorrow's rows sit under a
"Tomorrow" line, and a faint last line says where the published schedule ends,
or that the schedule couldn't be updated for a while.

The schedule is refreshed every 20 minutes while the app runs, open blade
or not, on a worker thread. The last one is cached so the card has something
to show as soon as the app starts. A failed scrape keeps the last schedule.
"""

import threading
import time
from datetime import date, timedelta

from gi.repository import GLib, Gtk

from .schedule import Interval, Schedule, fetch_schedule, load_cache, save_cache

# The utility updates its schedules a few times a day.
REFRESH_INTERVAL_S = 20 * 60
# After failing to update for this long, the card says how old its schedule is.
STALE_AFTER_S = 3600
# Lines of rows, the "Tomorrow" line and the note: as many as fit beside the AI usage card.
MAX_LINES = 4

type Stretch = tuple[float, float, bool]  # start, end, on


def _stretches(intervals: list[Interval], now: float) -> list[Stretch]:
    """The schedule from the stretch that holds `now` on, neighbours in the
    same state joined. Stops at the first gap in the schedule."""
    stretches: list[Stretch] = []
    for interval in intervals:
        if stretches and stretches[-1][1] != interval.start:
            break
        if stretches and stretches[-1][2] == interval.on:
            stretches[-1] = (stretches[-1][0], interval.end, interval.on)
        else:
            stretches.append((interval.start, interval.end, interval.on))
    while stretches and stretches[0][1] <= now:
        stretches.pop(0)
    if stretches and stretches[0][0] > now:
        return []  # the schedule doesn't cover now
    return stretches


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def _is_midnight(at: float) -> bool:
    local = time.localtime(at)
    return local.tm_hour == local.tm_min == 0


def _day(at: float) -> date:
    return date.fromtimestamp(at)


def _end(at: float) -> str:
    """When a stretch ends: midnight is 24:00."""
    return "24:00" if _is_midnight(at) else _clock(at)


def _span(start: float, end: float) -> str:
    """A stretch's times, or "All day"."""
    if _is_midnight(start) and _is_midnight(end) and _day(end) == _day(start) + timedelta(days=1):
        return "All day"
    return f"{_clock(start)}–{_end(end)}"


def _duration(seconds: float) -> str:
    hours, minutes = divmod(round(seconds / 60), 60)
    if not hours:
        return f"{minutes}m"
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


def _day_name(day: date, today: date) -> str:
    return "Tomorrow" if day == today + timedelta(days=1) else day.strftime("%A")


class PowerOutage(Gtk.Box):
    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["power-outage"])
        self._schedule: Schedule | None = load_cache()
        self._fetching = False
        self._failed = False
        self._ticker = 0

        self.append(Gtk.Label(label="Power", xalign=0, css_classes=["power-title"]))
        self._rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.append(self._rows)

        self.connect("map", self._on_map)
        self.connect("unmap", self._on_unmap)
        if self._stale():
            self._refresh()
        self._render()
        GLib.timeout_add_seconds(REFRESH_INTERVAL_S, self._refresh)

    # Refreshing

    def _stale(self) -> bool:
        fetched_at = self._schedule.fetched_at if self._schedule else 0
        return time.time() - fetched_at >= REFRESH_INTERVAL_S

    def _on_map(self, _widget: Gtk.Widget) -> None:
        if self._stale():  # the timer lags behind after a suspend
            self._refresh()
        self._render()  # moves the rows along
        # Counts the current row down while the blade is open.
        self._ticker = GLib.timeout_add_seconds(60, self._tick)

    def _on_unmap(self, _widget: Gtk.Widget) -> None:
        if self._ticker:
            GLib.source_remove(self._ticker)
            self._ticker = 0

    def _tick(self) -> bool:
        self._render()
        return GLib.SOURCE_CONTINUE

    def _refresh(self) -> bool:
        if not self._fetching:
            self._fetching = True
            threading.Thread(target=self._fetch_in_background, daemon=True).start()
        return GLib.SOURCE_CONTINUE

    def _fetch_in_background(self) -> None:
        try:
            schedule = fetch_schedule(self._schedule)
        except Exception as e:  # noqa: BLE001 - any failure just keeps the old schedule
            print(f"ewidgets: power schedule update failed: {e}")
            schedule = None
        else:
            save_cache(schedule)
        GLib.idle_add(self._on_fetched, schedule)

    def _on_fetched(self, schedule: Schedule | None) -> bool:
        self._fetching = False
        self._failed = schedule is None
        if schedule:
            self._schedule = schedule
        self._render()
        return GLib.SOURCE_REMOVE

    # Drawing

    @staticmethod
    def _row(stretch: Stretch, length: str, current: bool, columns: list[Gtk.SizeGroup]) -> Gtk.Box:
        start, end, on = stretch
        state = "on" if on else "off"
        row = Gtk.Box(spacing=8, css_classes=["power-row", state] + (["current"] if current else []))
        row.set_tooltip_text(time.strftime("%A", time.localtime(start)))
        row.append(Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["power-dot"]))
        labels = (
            Gtk.Label(label=state.capitalize(), xalign=0, css_classes=["power-state"]),
            Gtk.Label(label=_span(start, end), xalign=0, css_classes=["power-time", "numeric"]),
        )
        for label, column in zip(labels, columns, strict=True):
            column.add_widget(label)
            row.append(label)
        row.append(Gtk.Label(label=length, xalign=1, hexpand=True, css_classes=["power-length", "numeric"]))
        return row

    def _line(self, text: str, css_class: str) -> None:
        self._rows.append(Gtk.Label(label=text, xalign=0, css_classes=[css_class]))

    def _render(self) -> None:
        while child := self._rows.get_first_child():
            self._rows.remove(child)

        now = time.time()
        today = _day(now)
        schedule = self._schedule
        stretches = _stretches(schedule.intervals if schedule else [], now)
        if not stretches:
            failed = self._failed or (schedule and not self._fetching)
            self._line("Schedule unavailable" if failed else "Loading…", "power-status")

        note = None
        if schedule and self._failed and now - schedule.fetched_at > STALE_AFTER_S:
            note = f"Couldn't update · as of {_clock(schedule.fetched_at)}"
        lines = 1 if note else 0

        # The state and time columns line up across the rows.
        columns = [Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(2)]
        day = today
        shown = 0
        for n, stretch in enumerate(stretches):
            start, end, on = stretch
            new_day = _day(start) > day
            if lines + 1 + new_day > MAX_LINES:
                break
            if new_day:
                day = _day(start)
                self._line(_day_name(day, today), "power-day")
            if n == 0:
                # What happens next, unless the schedule ends before that.
                length = f"{'Off' if on else 'On'} in {_duration(end - now)}" if len(stretches) > 1 else ""
            else:
                length = _duration(end - start)
            self._rows.append(self._row(stretch, length, n == 0, columns))
            lines += 1 + new_day
            shown += 1

        if not note and stretches and shown == len(stretches) and lines < MAX_LINES:
            end = stretches[-1][1]
            if _is_midnight(end) and _day(end) == today + timedelta(days=1):
                note = "Tomorrow's schedule isn't out yet"
            else:
                note = f"No schedule after {_end(end)} yet"
        if note:
            self._line(note, "power-note")

        if schedule:
            updated = time.strftime("Updated %H:%M", time.localtime(schedule.fetched_at))
            self.set_tooltip_text(f"{updated}\nQueue {schedule.queue}, from Zakarpattiaoblenergo")
