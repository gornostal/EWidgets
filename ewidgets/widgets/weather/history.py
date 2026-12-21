"""The home sensors' pages: a chart of the temperature and one of the humidity,
with a line per sensor, over the last 12, 24 or 48 hours.

Beside the chart is each sensor's newest value, or while the pointer is on the
chart, its value at that time.
"""

import math
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta

import cairo
from gi.repository import GLib, Graphene, Gtk, Pango

from .sensors import HISTORY_HOURS, Point, Sensor, fetch_sensors

REFRESH_INTERVAL_S = 10 * 60
# Hours shown -> hours between the times under the chart. The first is the default.
RANGES = {12: 3, 24: 6, HISTORY_HOURS: 12}
# One colour each: the accent and its pair.
MAX_SENSORS = 2
# The sensors report at least hourly. A longer silence breaks the line, and
# makes the newest value too old to show as current.
MAX_SILENCE_S = 2 * 3600

CHART_MIN_WIDTH = 120
LINE_WIDTH = 2
DOT_RADIUS = 3
LABEL_GAP = 4
GRID_STEPS = 2  # the value axis always has this many steps


def _nearest(points: list[Point], at: float) -> Point | None:
    return min(points, key=lambda point: abs(point[0] - at)) if points else None


def _value_axis(values: list[float], min_step: int) -> tuple[int, int]:
    """The lowest gridline and the step between gridlines: the smallest round
    step whose grid holds all the values."""
    low, high = min(values), max(values)
    step = min_step
    while True:
        first, last = math.floor(low / step), math.ceil(high / step)
        if last - first <= GRID_STEPS:
            break
        step *= 2
    while last - first < GRID_STEPS:  # room to spare: add it on the side the line is closer to
        if low - first * step < last * step - high:
            first -= 1
        else:
            last += 1
    return first * step, step


class _Chart(Gtk.Widget):
    """Lines over time. `on_hover(time)` runs with the time of the reading
    under the pointer, and with None once the pointer leaves."""

    def __init__(self, unit: str, min_step: int, on_hover: Callable[[float | None], None]) -> None:
        super().__init__(hexpand=True, css_classes=["sensor-chart"])
        self._unit = unit
        self._min_step = min_step
        self._on_hover = on_hover
        self._lines: list[tuple[list[Point], Gtk.Widget]] = []
        self._hours = next(iter(RANGES))
        self._start = self._end = 0.0
        self._status = ""
        self._pointer: float | None = None  # x
        self._hovered: float | None = None  # time

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda _c, x, _y: self._point_at(x))
        motion.connect("motion", lambda _c, x, _y: self._point_at(x))
        motion.connect("leave", lambda _c: self._point_at(None))
        self.add_controller(motion)

    def set(self, lines: list[tuple[list[Point], Gtk.Widget]], hours: int, status: str) -> None:
        """Each line comes with the widget whose text colour it's drawn in.
        `status` shows when there is nothing to draw."""
        self._hours = hours
        self._end = time.time()
        self._start = self._end - hours * 3600
        self._lines = [([p for p in points if self._start <= p[0] <= self._end], key) for points, key in lines]
        self._status = status
        self._hovered = None
        self._point_at(self._pointer)
        self.queue_draw()

    # Layout: the times run under the plot, the values down its right side.

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        size = CHART_MIN_WIDTH if orientation == Gtk.Orientation.HORIZONTAL else 4 * self._text_size("0")[1]
        return size, size, -1, -1

    def _text_size(self, text: str) -> tuple[int, int]:
        return self.create_pango_layout(text).get_pixel_size()

    def _plot(self) -> tuple[float, float, float]:
        """The plot's right, top and bottom; its left is 0."""
        width, height = self._text_size(f"00{self._unit}")
        return self.get_width() - width - LABEL_GAP, height / 2, self.get_height() - height - 2

    def axis_width(self) -> int:
        """The width of the values down the right side."""
        return round(self.get_width() - self._plot()[0])

    def in_right_half(self, at: float) -> bool:
        return at > (self._start + self._end) / 2

    def _x(self, at: float, right: float) -> float:
        return (at - self._start) / (self._end - self._start) * right

    # Pointing

    def _point_at(self, x: float | None) -> None:
        self._pointer = x
        nearest = None
        if x is not None and self._end:
            at = self._start + x / self._plot()[0] * (self._end - self._start)
            nearest = _nearest([point for points, _ in self._lines for point in points], at)
        hovered = nearest[0] if nearest else None
        if hovered != self._hovered:
            self._hovered = hovered
            self._on_hover(hovered)
            self.queue_draw()

    # Drawing

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        width, height = self.get_width(), self.get_height()
        values = [value for points, _ in self._lines for _, value in points]
        if not values:
            text_width, text_height = self._text_size(self._status)
            self._text(snapshot, self._status, (width - text_width) / 2, (height - text_height) / 2)
            return

        right, top, bottom = self._plot()
        low, step = _value_axis(values, self._min_step)

        def y_of(value: float) -> float:
            return bottom - (value - low) / (step * GRID_STEPS) * (bottom - top)

        cr = snapshot.append_cairo(Graphene.Rect().init(0, 0, width, height))
        color = self.get_color()
        cr.set_line_width(1)
        cr.set_source_rgba(color.red, color.green, color.blue, color.alpha * 0.35)
        for i in range(GRID_STEPS + 1):
            value = low + i * step
            y = round(y_of(value)) + 0.5
            cr.move_to(0, y)
            cr.line_to(right, y)
            text = f"{value}{self._unit}"
            self._text(snapshot, text, right + LABEL_GAP, y - self._text_size(text)[1] / 2)
        cr.stroke()
        self._draw_times(snapshot, right, bottom + 2)

        if self._hovered is not None:
            cr.set_source_rgba(color.red, color.green, color.blue, color.alpha)
            x = round(self._x(self._hovered, right)) + 0.5
            cr.move_to(x, top)
            cr.line_to(x, bottom)
            cr.stroke()

        cr.set_line_width(LINE_WIDTH)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        for points, key in self._lines:
            line = key.get_color()
            cr.set_source_rgba(line.red, line.green, line.blue, line.alpha)
            previous = -math.inf
            for at, value in points:
                x, y = self._x(at, right), y_of(value)
                if at - previous > MAX_SILENCE_S:
                    cr.move_to(x, y)  # with the round cap, a lone reading is a dot
                cr.line_to(x, y)
                previous = at
            cr.stroke()
            marked = _nearest(points, self._hovered) if self._hovered is not None else None
            if marked and self._hovered is not None and abs(marked[0] - self._hovered) <= MAX_SILENCE_S / 2:
                cr.arc(self._x(marked[0], right), y_of(marked[1]), DOT_RADIUS, 0, 2 * math.pi)
                cr.fill()

    def _draw_times(self, snapshot: Gtk.Snapshot, right: float, y: float) -> None:
        midnight = datetime.fromtimestamp(self._start).replace(hour=0, minute=0, second=0, microsecond=0)
        for hour in range(0, self._hours + 25, RANGES[self._hours]):
            tick = midnight + timedelta(hours=hour)
            text = tick.strftime("%H:%M" if tick.hour else "%a")
            text_width = self._text_size(text)[0]
            x = self._x(tick.timestamp(), right) - text_width / 2
            if x >= 0 and x + text_width <= right:
                self._text(snapshot, text, x, y)

    def _text(self, snapshot: Gtk.Snapshot, text: str, x: float, y: float) -> None:
        snapshot.save()
        snapshot.translate(Graphene.Point().init(round(x), round(y)))
        snapshot.append_layout(self.create_pango_layout(text), self.get_color())
        snapshot.restore()


class _Page(Gtk.Box):
    """One measurement: its name, the hours to show and each sensor's value, beside the chart."""

    def __init__(
        self, title: str, field: str, unit: str, decimals: int, min_step: int, on_range: Callable[[int], None]
    ) -> None:
        super().__init__(spacing=14)
        self._field = field
        self._unit = unit
        self._decimals = decimals
        self._sensors: list[Sensor] = []

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, valign=Gtk.Align.CENTER, hexpand=False)
        header = Gtk.Box(spacing=10)
        header.append(Gtk.Label(label=title, xalign=0, hexpand=True, css_classes=["sensor-title"]))
        ranges = Gtk.Box(valign=Gtk.Align.CENTER)
        header.append(ranges)
        side.append(header)
        self._rows: list[tuple[Gtk.Box, Gtk.Widget, Gtk.Label, Gtk.Label]] = []
        for series in range(MAX_SENSORS):
            row = Gtk.Box(spacing=6, visible=False)
            dot = Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["sensor-dot", f"series-{series}"])
            name = Gtk.Label(
                xalign=0,
                hexpand=True,
                ellipsize=Pango.EllipsizeMode.END,
                max_width_chars=10,
                css_classes=["sensor-name"],
            )
            value = Gtk.Label(xalign=1, css_classes=["sensor-value", "numeric"])
            for child in (dot, name, value):
                row.append(child)
            side.append(row)
            self._rows.append((row, dot, name, value))

        self._ranges: dict[int, Gtk.ToggleButton] = {}
        for hours in RANGES:
            button = Gtk.ToggleButton(
                label=f"{hours}h", tooltip_text=f"Last {hours} hours", css_classes=["sensor-range", "numeric"]
            )
            if self._ranges:
                button.set_group(next(iter(self._ranges.values())))
            button.connect("toggled", lambda b, hours=hours: on_range(hours) if b.get_active() else None)
            self._ranges[hours] = button
            ranges.append(button)
        self.append(side)

        self._chart = _Chart(unit, min_step, self._show_values)
        # The time under the pointer, over the half of the chart the pointer isn't on.
        self._time = Gtk.Label(
            visible=False, can_target=False, valign=Gtk.Align.START, css_classes=["sensor-time", "numeric"]
        )
        overlay = Gtk.Overlay(child=self._chart)
        overlay.add_overlay(self._time)
        self.append(overlay)

    def set(self, sensors: list[Sensor], hours: int, status: str) -> None:
        self._sensors = sensors
        self._ranges[hours].set_active(True)
        for (row, _dot, name, _value), sensor in zip(self._rows, sensors, strict=False):
            row.set_visible(True)
            name.set_label(sensor.name.capitalize())
        self._show_values(None)
        lines = [
            (sensor.history[self._field], dot) for (_, dot, _, _), sensor in zip(self._rows, sensors, strict=False)
        ]
        self._chart.set(lines, hours, status)

    def _show_values(self, at: float | None) -> None:
        """The values at a time, or the current ones."""
        self._time.set_visible(at is not None)
        if at is not None:
            self._time.set_label(datetime.fromtimestamp(at).strftime("%a %H:%M"))
            on_right = self._chart.in_right_half(at)
            self._time.set_halign(Gtk.Align.START if on_right else Gtk.Align.END)
            self._time.set_margin_end(0 if on_right else self._chart.axis_width())
        for (_, _, _, label), sensor in zip(self._rows, self._sensors, strict=False):
            point = _nearest(sensor.history[self._field], time.time() if at is None else at)
            reach = MAX_SILENCE_S if at is None else MAX_SILENCE_S / 2
            known = point and abs(point[0] - (time.time() if at is None else at)) <= reach
            label.set_label(f"{point[1]:.{self._decimals}f}{self._unit}" if point and known else "–")


class SensorHistory:
    """Keeps the two pages up to date, whether the blade is open or not."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._sensors: list[Sensor] = []
        self._hours = next(iter(RANGES))
        self._status = "Loading…"
        self._fetching = False
        self._fetched_at = 0.0
        self.pages = [
            _Page("Temp", "temperature", "°", 1, 1, self._set_hours),
            _Page("Humidity", "humidity", "%", 0, 5, self._set_hours),
        ]
        self.pages[0].connect("map", self._on_map)
        self._render()
        self._refresh()
        GLib.timeout_add_seconds(REFRESH_INTERVAL_S, self._refresh)

    def _set_hours(self, hours: int) -> None:
        if hours != self._hours:
            self._hours = hours
            self._render()

    def _on_map(self, _widget: Gtk.Widget) -> None:
        self._render()  # moves the time along
        # The timer stands still while the computer sleeps.
        if time.time() - self._fetched_at >= REFRESH_INTERVAL_S:
            self._refresh()

    def _refresh(self) -> bool:
        if not self._fetching:
            self._fetching = True
            threading.Thread(target=self._fetch_in_background, daemon=True).start()
        return GLib.SOURCE_CONTINUE

    def _fetch_in_background(self) -> None:
        try:
            sensors = fetch_sensors(self._url)
        except Exception as e:  # noqa: BLE001 - any failure just keeps the old readings
            print(f"ewidgets: sensor update failed: {e}")
            sensors = None
        GLib.idle_add(self._on_fetched, sensors)

    def _on_fetched(self, sensors: list[Sensor] | None) -> bool:
        self._fetching = False
        if sensors is None:
            self._status = "Sensors unavailable"
        else:
            self._status = "No readings"
            self._sensors = sensors[:MAX_SENSORS]
            self._fetched_at = time.time()
        self._render()
        return GLib.SOURCE_REMOVE

    def _render(self) -> None:
        for page in self.pages:
            page.set(self._sensors, self._hours, self._status)
