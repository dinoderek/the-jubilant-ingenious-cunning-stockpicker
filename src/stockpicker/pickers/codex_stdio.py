"""Strict, deadline-bound JSON-RPC over the Codex CLI's stdio."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from stockpicker.pickers.session import read_events

MAX_EVENT = 8 * 1024 * 1024
MAX_STREAM = 64 * 1024 * 1024
CHUNK = 64 * 1024
Event = dict[str, Any]


class ProtocolError(ValueError):
    """The CLI could not establish or complete a valid session."""


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("Codex session deadline expired")
    return seconds


def call_before[T](function: Callable[[], T], deadline: float) -> T:
    """Limit how long the transport waits for a guard, tool or process status."""
    result: Future[T] = Future()

    def run() -> None:
        try:
            result.set_result(function())
        except Exception as error:
            result.set_exception(error)

    remaining(deadline)
    threading.Thread(target=run, daemon=True).start()
    value = result.result(timeout=remaining(deadline))
    remaining(deadline)
    return value


def _ready(fd: int, event: int, deadline: float) -> None:
    with selectors.DefaultSelector() as selector:
        selector.register(fd, event)
        if not selector.select(remaining(deadline)):
            raise TimeoutError("Codex stdio stopped responding")


def obj(value: object) -> Event:
    if not isinstance(value, dict):
        raise ProtocolError("expected a JSON object")
    return value


def required_text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ProtocolError("expected a nonempty protocol string")
    return value


def stderr_tail(path: Path, kept: int) -> str:
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - kept))
        return stream.read().decode("utf-8", errors="replace")


class Stdio:
    def __init__(self, process: subprocess.Popen[bytes], deadline: float) -> None:
        assert process.stdin is not None
        assert process.stdout is not None
        self._input = process.stdin.fileno()
        self._output = process.stdout.fileno()
        os.set_blocking(self._input, False)
        os.set_blocking(self._output, False)
        self.deadline = deadline
        self.events: list[Event] = []
        self._buffer = bytearray()
        self._received = 0
        self._sequence = 0

    def send(self, message: Mapping[str, Any]) -> None:
        data = memoryview((json.dumps(message) + "\n").encode("utf-8"))
        while data:
            _ready(self._input, selectors.EVENT_WRITE, self.deadline)
            try:
                data = data[os.write(self._input, data) :]
            except BlockingIOError:
                continue

    def receive(self, *, private_id: int | None = None) -> Event:
        remaining(self.deadline)
        private = private_id is not None
        line = self._line(private)
        parsed = read_events([line])
        event = parsed[0] if parsed else {"unparsed": line}
        method = event.get("method")
        private_reply = (
            "method" not in event and private_id is not None and event.get("id") == private_id
        )
        account_event = isinstance(method, str) and method.startswith("account/")
        if "unparsed" in event:
            self._unparsed(line, private)
            raise ProtocolError("malformed Codex JSON-RPC event")
        if not private_reply and not account_event:
            self.events.append(event)
        if "method" in event:
            required_text(method)
            obj(event.get("params", {}))
        elif "id" not in event or ("result" in event) == ("error" in event):
            raise ProtocolError("invalid Codex JSON-RPC envelope")
        return event

    def _unparsed(self, line: str, private: bool) -> None:
        self.events.append({"unparsed": "<private Codex RPC>" if private else line})

    def _line(self, private: bool) -> str:
        while (end := self._buffer.find(b"\n")) < 0:
            if len(self._buffer) > MAX_EVENT:
                raise ProtocolError("Codex event exceeded its size limit")
            _ready(self._output, selectors.EVENT_READ, self.deadline)
            try:
                chunk = os.read(self._output, CHUNK)
            except BlockingIOError:
                continue
            if not chunk:
                if self._buffer:
                    self._unparsed(self._buffer.decode("utf-8", "replace"), private)
                raise ProtocolError("Codex closed stdout before completing the protocol")
            self._received += len(chunk)
            if self._received > MAX_STREAM:
                raise ProtocolError("Codex stream exceeded its size limit")
            self._buffer.extend(chunk)
        if end > MAX_EVENT:
            raise ProtocolError("Codex event exceeded its size limit")
        line = bytes(self._buffer[:end])
        del self._buffer[: end + 1]
        try:
            return line.decode("utf-8")
        except UnicodeDecodeError as error:
            self._unparsed(line.decode("utf-8", "replace"), private)
            raise ProtocolError("Codex emitted invalid UTF-8") from error

    def rpc(self, method: str, params: Event, *, pending: list[Event] | None = None) -> Event:
        self._sequence += 1
        request = self._sequence
        self.send({"id": request, "method": method, "params": params})
        private_id = request if method.startswith("account/") else None
        while True:
            event = self.receive(private_id=private_id)
            if "method" not in event:
                if type(event["id"]) is not int or event["id"] != request:
                    raise ProtocolError("unexpected Codex reply identifier")
                if "error" in event:
                    raise ProtocolError(f"Codex refused the {method} request")
                return obj(event.get("result"))
            if pending is not None:
                pending.append(event)
            elif "id" in event:
                raise ProtocolError("Codex requested a capability before work was admitted")
