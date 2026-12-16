"""Fill an empty data folder with made-up printers, users, history and service.

Run as its own process, because Spooler's modules read DATA_DIR once, when
they are imported:

    DATA_DIR=/tmp/spooler-mock python3 -m scripts.mock.seed

Everything is invented: printers on this machine (127.0.0.1), two users, a history
over the last 60 days and a few service reminders. It refuses a folder that
already holds a Spooler, so a real one can't be written over.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from pathlib import Path

MARKER = ".spooler-mock"     # marks a folder this script made
PASSWORD = "secret12"
USERS = {"boss": "admin", "emma": "family"}
PRINTERS = [
    {"id": "mock-cc1", "ip": "127.0.0.1", "name": "Mock CC1", "printer_type": "cc1",
     "access_code": "", "auto_light": False},
    {"id": "mock-cc2", "ip": "127.0.0.1", "name": "Mock CC2", "printer_type": "cc2",
     "access_code": "", "auto_light": False},
]
FEATURES = {"job_queue": True, "print_requests": True, "advanced_control": True,
            "spoolman": False, "update_check": False}
# (file, minutes, grams, layers) the history is drawn from.
PRINTS = [
    ("dragon_0.2mm_PLA_6h12m.gcode", 372, 148.2, 412),
    ("bike-hook_x6.gcode", 95, 31.0, 120),
    ("cable-clips_0.16mm_PETG_48m.gcode", 48, 12.4, 90),
    ("lamp-shade_vase_PLA_3h05m.gcode", 185, 64.0, 610),
    ("gridfinity-bin_2x3_PLA_1h40m.gcode", 100, 41.5, 160),
    ("phone-stand_PETG_2h10m.gcode", 130, 52.3, 210),
]


def refuse_unless_empty_or_mock(data: Path) -> None:
    if data.exists() and any(data.iterdir()) and not (data / MARKER).exists():
        sys.exit(f"{data} already holds files that this script did not make; "
                 "give it an empty or new folder.")


def history(printer_id: str, name: str, now: float, rng: random.Random) -> list[dict]:
    entries = []
    t = now - 60 * 86400
    while True:
        t += rng.uniform(0.4, 2.2) * 86400
        if t > now - 3600:
            break
        filename, minutes, grams, layers = rng.choice(PRINTS)
        # Mostly finished; every so often stopped by hand or by a clog, so the
        # stats and the error codes have something to show.
        n = len(entries)
        outcome = "error" if n % 11 == 5 else "cancelled" if n % 7 == 3 else "complete"
        share = 1.0 if outcome == "complete" else rng.uniform(0.1, 0.8)
        seconds = int(minutes * 60 * share * rng.uniform(0.95, 1.1))
        started = t - seconds
        # Getting ready before the printer's clock (#315): mostly levelled starts.
        # Its own generator, so the rest of the seeded data stays as it was.
        prep = random.Random(int(t))
        levelled = prep.random() < 0.8
        prep_s = round(prep.uniform(480, 560) if levelled else prep.uniform(90, 130))
        entries.append({
            "id": f"{int(t):x}{rng.randrange(16**6):06x}",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)),
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
            "printer_id": printer_id, "printer_name": name, "filename": filename,
            "filament_g": round(grams * share, 1), "filament_mm": round(grams * share / 0.00298, 1),
            "print_time_s": seconds, "estimated_time_s": minutes * 60,
            "prep_s": prep_s, "levelled": levelled,
            "completed": outcome == "complete", "end_state": outcome,
            "stop_reason": {"cancelled": "user", "error": "nozzle_clog"}.get(outcome),
            "error_code": "103" if outcome == "error" else None,
            "error_message": "Nozzle clog detected" if outcome == "error" else None,
            "initiated_by": "user" if outcome == "cancelled" else None,
            "owner": rng.choice(list(USERS)), "queue_job_id": None, "pauses": [],
            "total_layers": layers, "current_layer": layers if outcome == "complete" else int(layers * share),
            "material": "PETG" if "PETG" in filename else "PLA", "vendor": "Elegoo",
        })
    return entries


def main() -> None:
    if "DATA_DIR" not in os.environ:
        sys.exit("Set DATA_DIR to the folder to fill.")
    data = Path(os.environ["DATA_DIR"])
    refuse_unless_empty_or_mock(data)
    if (data / MARKER).exists():
        print(f"{data} is already filled; leaving it as it is.")
        return
    data.mkdir(parents=True, exist_ok=True)
    (data / MARKER).write_text("Made by scripts/mock/seed.py: all of it is made up.\n")

    # Spooler's own modules write their own files, so the format is always current.
    import persistence
    import service
    import users

    rng = random.Random(7)
    now = time.time()
    (data / "printers.json").write_text(json.dumps(PRINTERS, indent=2))
    (data / "features.json").write_text(json.dumps(FEATURES, indent=2))
    for name, role in USERS.items():
        users.create_user(name, PASSWORD, role)
    for p in PRINTERS:
        for entry in history(p["id"], p["name"], now, rng):
            persistence.append_history(entry)
        service.add_task(p["id"], "Lubricate the rods", 200, "lubrication")
        service.add_task(p["id"], "Clean the build plate", 14, "cleaning", unit="days")
        service.add_task(p["id"], "Check the belts", 40, "belt")
        service.add_log(p["id"], "nozzle", "Swapped to a hardened 0.4 mm nozzle.",
                        date=time.strftime("%Y-%m-%d", time.localtime(now - 20 * 86400)))
    print(f"Made-up data written to {data}")


if __name__ == "__main__":
    main()
