"""How long a printer takes to get ready before its own clock starts (#315).

Heating, levelling and homing happen before the printer counts print time, so
neither the printer's time left nor the slicer's estimate includes them. Each
print records that time (`prep_s`) and whether it levelled; a printer's figure
is the median of its recent prints, separately with and without levelling.
"""

from statistics import median

RECENT = 10        # the newest prints that count
MIN_PRINTS = 3     # fewer than this teaches nothing: today's behaviour


def _median(values: list[int]) -> int | None:
    recent = values[-RECENT:]
    return round(median(recent)) if len(recent) >= MIN_PRINTS else None


def learn(history: list[dict], printer_id: str) -> dict:
    """{"levelled", "plain", "any"}: seconds, or None until there are enough
    prints. `history` is oldest first, as persistence keeps it."""
    mine = [e for e in history
            if e.get("printer_id") == printer_id and isinstance(e.get("prep_s"), (int, float))]
    return {
        "levelled": _median([e["prep_s"] for e in mine if e.get("levelled") is True]),
        "plain":    _median([e["prep_s"] for e in mine if e.get("levelled") is False]),
        "any":      _median([e["prep_s"] for e in mine]),
    }


def expected(learned: dict, levelled: bool | None) -> int | None:
    """The time to expect for a start with or without levelling (None: not
    known), falling back to all prints when that kind has too few."""
    kind = None if levelled is None else ("levelled" if levelled else "plain")
    return (learned.get(kind) if kind else None) or learned.get("any")


def left(learned: dict, elapsed_s: float, levelled: bool | None) -> int | None:
    """What is still to come of the preparation, `elapsed_s` into it. 0 once it
    is overdue: the print starts any moment, nothing more to add."""
    total = expected(learned, levelled)
    if total is None:
        return None
    return max(0, round(total - elapsed_s))
