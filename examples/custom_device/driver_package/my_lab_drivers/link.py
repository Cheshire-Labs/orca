"""A text line sent to an instrument's controller over TCP, and its one-line answer."""

import asyncio

from cheshire_drivers.driver_errors import DriverOutcomeUnknownError

DEFAULT_PORT = 5000


class LineLink:
    def __init__(self, host: str, port: int | None) -> None:
        self._host = host
        self._port = port or DEFAULT_PORT
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    @property
    def is_open(self) -> bool:
        return self._writer is not None

    async def open(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(self._host, self._port)

    async def ask(self, line: str) -> str:
        if self._reader is None or self._writer is None:
            raise RuntimeError("the link is not open; initialize the device first")
        self._writer.write(f"{line}\n".encode())
        await self._writer.drain()
        answer = (await self._reader.readline()).decode().strip()
        if not answer:
            # The controller closed the link, so nobody knows whether the command ran.
            raise DriverOutcomeUnknownError(f"no answer to {line!r}")
        return answer
