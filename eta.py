"""
Time left for a print from the slicer's own time map (#158).

The printer's remaining-time figure is re-estimated by the printer and can jump
by many minutes between two layers (#154). The slicer wrote the time each layer
starts at (gcode.scan_file's time_map, its schedule at 100 % speed); measuring
how fast this print actually goes against that schedule gives a steadier
figure:

    pace       = printer time / file time, over the recent part of the print
    time left  = file time still to print x pace - time already in this layer

The pace is measured over about the last tenth of the print, not all of it:
the first layer (bed, purge, slow speeds) and the top layers run slower than
the middle. A changed speed factor shows up in the pace by itself. While the
print is paused the figure stands still.

Pure: no printer, no clock. Step 1 of #158 only logs it next to the printer's
own figure (printers/base.py); nothing shows it yet.
"""

WINDOW_SHARE = 0.10        # the pace is measured over this share of the file's time ...
MIN_WINDOW_S = 300         # ... but over at least five minutes of it


class Estimate:
    """Time left for one print. update() with each status; None until it knows."""

    def __init__(self, time_map: dict):
        self.total = float(time_map["total_s"])
        self.starts = [float(s) for s in time_map["layer_start_s"]]
        self.window = max(self.total * WINDOW_SHARE, MIN_WINDOW_S)
        self.samples: list[tuple[float, float]] = []    # (file time, printer time) at each layer start
        self.layer: int | None = None
        self.last: float | None = None

    def update(self, layer: int, elapsed_s: float, paused: bool = False) -> float | None:
        """The time left in seconds, given the 0-based layer being printed and
        the printer's elapsed print time."""
        if paused:
            return self.last
        if not 0 <= layer < len(self.starts):
            return self.last
        if self.layer is None or layer > self.layer:
            self.layer = layer
            self.samples.append((self.starts[layer], float(elapsed_s)))
        f1, e1 = self.samples[-1]
        self.last = max(0.0, (self.total - f1) * self.pace() - (elapsed_s - e1))
        return self.last

    def pace(self) -> float:
        """Printer seconds per file second over the recent window; 1 until the
        window holds some file time."""
        f1, e1 = self.samples[-1]
        for f0, e0 in self.samples:
            if f0 >= f1 - self.window:
                return (e1 - e0) / (f1 - f0) if f1 > f0 else 1.0
        return 1.0


class Shadow:
    """Step 1 of #158: the file's figure next to the printer's, for the log
    only. observe() returns a line to log at each quarter of the print (by the
    file's time); summary() scores both against the real finish."""

    def __init__(self, time_map: dict):
        self.estimate = Estimate(time_map)
        self.noted: list[tuple[int, float, float, float]] = []   # (percent, elapsed, printer left, file left)
        self._next_quarter = 1

    def observe(self, layer: int, elapsed_s: float, printer_remaining: float,
                paused: bool = False) -> str | None:
        e = self.estimate
        file_left = e.update(layer, elapsed_s, paused)
        if paused or file_left is None or e.layer is None or self._next_quarter > 3:
            return None
        progress = e.starts[e.layer] / e.total if e.total else 0.0
        if progress < self._next_quarter / 4:
            return None
        quarter = min(int(progress * 4), 3)        # the last quarter passed; a long layer can skip one
        pct = quarter * 25
        self._next_quarter = quarter + 1
        self.noted.append((pct, float(elapsed_s), float(printer_remaining), file_left))
        return (f"{pct} % (layer {e.layer}): printer {printer_remaining:.0f} s left, "
                f"file {file_left:.0f} s left (pace {e.pace():.2f})")

    def summary(self, actual_s: float) -> str | None:
        """How far each figure's finish was from the real one, at each quarter."""
        if not self.noted:
            return None
        parts = [f"at {pct} %: printer {_minutes(elapsed + printer - actual_s)}, "
                 f"file {_minutes(elapsed + file_left - actual_s)}"
                 for pct, elapsed, printer, file_left in self.noted]
        return "finish predicted " + "; ".join(parts)


def _minutes(seconds: float) -> str:
    return f"{round(seconds / 60):+d} min"
