#!/usr/bin/env python3
"""Run Spooler against made-up printers, to try its buttons without a printer.

    python3 scripts/mock_spooler.py            # http://127.0.0.1:8090/
    python3 scripts/mock_spooler.py --minutes 1 --data /tmp/my-mock

It fills a data folder with made-up printers, users, history and service
(scripts/mock/seed.py), starts a made-up CC1 on 127.0.0.1:3030 and a made-up
CC2 with its MQTT broker on 127.0.0.1:1883, each speaking the printer's own
protocol (scripts/mock/cc1.py, cc2.py), and starts the real
server.py against them on ports of its own, so a Spooler already running on
the defaults is left alone. Ctrl-C stops all of it; the data folder is kept,
so the next run picks up where this one stopped.

Sign in as boss (admin) or emma (family), password secret12. The server
listens on every interface like a real one, so run it on a network you trust.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.mock import seed
from scripts.mock.cc1 import MockCC1, MockFile
from scripts.mock.cc2 import MockCC2

CC1_PORT = 3030
CC2_PORT = 1883    # fixed in the CC2 driver, as on the printer
FILES = [
    MockFile("dragon_0.2mm_PLA_6h12m.gcode", size=14_100_000, layers=412, filament_mm=49_700),
    MockFile("bike-hook_x6.gcode", size=3_200_000, layers=120, filament_mm=10_400),
    MockFile("cable-clips_0.16mm_PETG_48m.gcode", size=1_900_000, layers=90, filament_mm=4_100),
    MockFile("a-really-long-file-name-for-the-shelf-bracket_0.2mm_PLA_2h30m.gcode",
             size=793_000, layers=180, filament_mm=15_600),
]


def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


async def run(args: argparse.Namespace) -> int:
    data = Path(args.data).expanduser().resolve()
    seed.refuse_unless_empty_or_mock(data)
    env = {**os.environ, "DATA_DIR": str(data)}
    # An argument list, no shell: nothing here is parsed by one.
    filler = await asyncio.create_subprocess_exec(sys.executable, "-m", "scripts.mock.seed", cwd=ROOT, env=env)
    if await filler.wait():
        return 1

    ports = {"HTTP_PORT": args.port, "WS_PORT": args.port + 1, "WSS_PORT": args.port + 2,
             "HTTPS_PORT": args.port + 3}
    busy = [p for p in [CC1_PORT, *ports.values()] if not port_free(p)]
    if busy:
        print(f"Port {', '.join(map(str, busy))} is already in use. Stop what uses it, "
              f"or pick other ports with --port.", file=sys.stderr)
        return 1

    cc1 = MockCC1(files=list(FILES), print_seconds=args.minutes * 60)
    printers = [await cc1.serve("127.0.0.1", CC1_PORT)]
    # 1883 is MQTT's own port, so a local Mosquitto or Home Assistant may hold it.
    cc2 = MockCC2(files=list(FILES), print_seconds=args.minutes * 60)
    if port_free(CC2_PORT):
        printers.append(await cc2.serve("127.0.0.1", CC2_PORT))
        cc2_line = f"Mock CC2 on 127.0.0.1:{CC2_PORT}"
    else:
        cc2_line = f"Mock CC2 skipped: port {CC2_PORT} is in use (an MQTT broker?), so it shows offline"
    server = await asyncio.create_subprocess_exec(
        sys.executable, "server.py", cwd=ROOT,
        env={**env, **{k: str(v) for k, v in ports.items()},
             "AUTH_ENABLED": "true", "HTTPS_ENABLED": "false"})
    web = Path(os.environ.get("SPOOLER_WEB_DIR") or ROOT / "web" / "build")
    page = f"http://127.0.0.1:{args.port}/" if (web / "index.html").exists() else (
        f"http://127.0.0.1:{args.port}/  (the previous pages: the new ones need a build first, "
        f"cd web && npm ci && npm run build)")
    print(f"\n  Spooler with made-up printers: {page}"
          f"\n  Sign in as boss (admin) or emma (family), password {seed.PASSWORD}"
          f"\n  Mock CC1 on 127.0.0.1:{CC1_PORT}; {cc2_line}"
          f"\n  A print takes {args.minutes:g} min"
          f"\n  Data: {data}\n  Ctrl-C stops it.\n", flush=True)
    try:
        return await server.wait()
    finally:
        if server.returncode is None:
            server.terminate()
            await server.wait()
        cc2.stop()
        for s in printers:
            s.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8090,
                    help="the web page's port; the next three are used too (default 8090)")
    ap.add_argument("--minutes", type=float, default=3, help="how long a print takes (default 3)")
    ap.add_argument("--data", default=str(Path(tempfile.gettempdir()) / "spooler-mock"),
                    help="the data folder: new, empty, or one this script made")
    args = ap.parse_args()
    try:
        sys.exit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
