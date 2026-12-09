"""The smallest MQTT 3.1.1 broker the mock CC2 needs, on asyncio streams.

A real CC2 runs its own broker on port 1883 and Spooler connects to it as a
client, so the mock does the same: this broker plus a printer that reads and
writes through it (scripts/mock/cc2.py). It knows CONNECT (with the access
code as password), SUBSCRIBE and UNSUBSCRIBE with + and # wildcards, PUBLISH
at QoS 0 and 1, PINGREQ and DISCONNECT; nothing is retained or persisted.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

CONNECT, CONNACK, PUBLISH, PUBACK = 1, 2, 3, 4
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK = 8, 9, 10, 11
PINGREQ, PINGRESP, DISCONNECT = 12, 13, 14
NOT_AUTHORIZED = 5    # CONNACK return code for a wrong user name or password

OnPublish = Callable[[str, bytes], Awaitable[None]]


def matches(pattern: str, topic: str) -> bool:
    """MQTT topic filter matching: + is one level, # is the rest."""
    p, t = pattern.split("/"), topic.split("/")
    for i, part in enumerate(p):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(p) == len(t)


def _length(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _string(s: str) -> bytes:
    b = s.encode()
    return len(b).to_bytes(2, "big") + b


def _packet(kind: int, body: bytes, flags: int = 0) -> bytes:
    return bytes([kind << 4 | flags]) + _length(len(body)) + body


class _Client:
    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        self.filters: set[str] = set()

    def send(self, data: bytes) -> None:
        if not self.writer.is_closing():
            self.writer.write(data)


class Broker:
    def __init__(self, password: str | None = None, on_publish: OnPublish | None = None):
        self.password = password          # None: any password is accepted
        self.on_publish = on_publish      # the mock printer reads what clients publish
        self.clients: list[_Client] = []

    async def serve(self, host: str = "127.0.0.1", port: int = 1883) -> asyncio.Server:
        return await asyncio.start_server(self._client, host, port)

    async def publish(self, topic: str, payload: bytes) -> None:
        msg = _packet(PUBLISH, _string(topic) + payload)
        for c in list(self.clients):
            if any(matches(f, topic) for f in c.filters):
                c.send(msg)
                await c.writer.drain()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = _Client(writer)
        try:
            while True:
                head = (await reader.readexactly(1))[0]
                size, shift = 0, 0
                while True:
                    b = (await reader.readexactly(1))[0]
                    size += (b & 0x7F) << shift
                    shift += 7
                    if not b & 0x80:
                        break
                body = await reader.readexactly(size)
                if not await self._packet(client, head >> 4, head & 0x0F, body):
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if client in self.clients:
                self.clients.remove(client)
            writer.close()

    async def _packet(self, client: _Client, kind: int, flags: int, body: bytes) -> bool:
        if kind == CONNECT:
            return self._connect(client, body)
        if kind == SUBSCRIBE:
            pid, i, granted = body[:2], 2, bytearray()
            while i < len(body):
                n = int.from_bytes(body[i:i + 2], "big")
                client.filters.add(body[i + 2:i + 2 + n].decode())
                granted.append(min(body[i + 2 + n], 1))
                i += 3 + n
            client.send(_packet(SUBACK, pid + bytes(granted)))
        elif kind == UNSUBSCRIBE:
            pid, i = body[:2], 2
            while i < len(body):
                n = int.from_bytes(body[i:i + 2], "big")
                client.filters.discard(body[i + 2:i + 2 + n].decode())
                i += 2 + n
            client.send(_packet(UNSUBACK, pid))
        elif kind == PUBLISH:
            n = int.from_bytes(body[:2], "big")
            topic, rest = body[2:2 + n].decode(), body[2 + n:]
            if (flags >> 1) & 3:                       # QoS 1 or 2: a packet id, acknowledged
                client.send(_packet(PUBACK, rest[:2]))
                rest = rest[2:]
            await self.publish(topic, rest)
            if self.on_publish:
                await self.on_publish(topic, rest)
        elif kind == PINGREQ:
            client.send(_packet(PINGRESP, b""))
        elif kind == DISCONNECT:
            return False
        await client.writer.drain()
        return True

    def _connect(self, client: _Client, body: bytes) -> bool:
        i = 2 + int.from_bytes(body[:2], "big") + 1    # protocol name, level
        flags = body[i]
        i += 3                                          # flags, keepalive
        fields = []
        while i < len(body):
            n = int.from_bytes(body[i:i + 2], "big")
            fields.append(body[i + 2:i + 2 + n])
            i += 2 + n
        # client id, [will topic, will message], [user name], [password]
        password = fields[-1].decode() if flags & 0x40 else ""
        if self.password is not None and password != self.password:
            client.send(_packet(CONNACK, bytes([0, NOT_AUTHORIZED])))
            return False
        self.clients.append(client)
        client.send(_packet(CONNACK, bytes([0, 0])))
        return True
