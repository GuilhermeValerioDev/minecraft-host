"""Tailing container logs and fanning them out to browsers.

One :class:`LogTail` process follows ``<engine> logs -f`` for a container and
publishes every line to the event hub. The manager reference-counts viewers
per instance so the follow process stops again once no page is watching.
"""

from __future__ import annotations

import subprocess
import threading
from collections import deque

from ..engine import Engine
from ..errors import MchostError
from .events import EventHub

BUFFER_LINES = 5000
SNAPSHOT_LINES = 200


class LogTail:
    """Follow one container's logs and broadcast the lines."""

    def __init__(
        self,
        engine: Engine,
        slug: str,
        hub: EventHub,
        *,
        buffer_lines: int = BUFFER_LINES,
    ) -> None:
        self.engine = engine
        self.slug = slug
        self.hub = hub
        self.buffer: deque[str] = deque(maxlen=buffer_lines)
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._lock = threading.Lock()

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> bool:
        """Start following; returns False when already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stopping = False
            argv = [
                self.engine.info.binary,
                "logs",
                "--tail",
                str(SNAPSHOT_LINES),
                "-f",
                self.engine.container_name(self.slug),
            ]
            try:
                self._proc = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    errors="replace",
                )
            except OSError:
                self._proc = None
                return False
            self._thread = threading.Thread(
                target=self._pump, daemon=True, name=f"logs-{self.slug}"
            )
            self._thread.start()
            return True

    def _pump(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                if not line and self._stopping:
                    break
                with self._lock:
                    self.buffer.append(line)
                self.hub.publish("log", slug=self.slug, line=line)
        finally:
            self._shutdown_process(proc)
            with self._lock:
                self._proc = None

    def _shutdown_process(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass

    def stop(self) -> None:
        self._stopping = True
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    # -- queries ---------------------------------------------------------------

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def recent(self, limit: int | None = None) -> list[str]:
        with self._lock:
            lines = list(self.buffer)
        if limit is not None:
            lines = lines[-limit:]
        return lines


def snapshot(engine: Engine, slug: str, limit: int = SNAPSHOT_LINES) -> list[str]:
    """One-shot ``<engine> logs --tail N`` without following."""
    argv = [
        engine.info.binary,
        "logs",
        "--tail",
        str(limit),
        engine.container_name(slug),
    ]
    try:
        result = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return [line for line in (result.stdout or "").splitlines() if line.strip()]


class LogTailManager:
    """Reference-counted access to per-instance :class:`LogTail`s."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tails: dict[str, tuple[LogTail, int]] = {}

    def acquire(
        self, engine: Engine, slug: str, hub: EventHub
    ) -> LogTail | None:
        """Start (or reuse) a tail for ``slug`` and count one viewer."""
        with self._lock:
            entry = self._tails.get(slug)
            if entry is not None:
                tail, viewers = entry
                self._tails[slug] = (tail, viewers + 1)
                tail.start()
                return tail
            tail = LogTail(engine, slug, hub)
            if not tail.start():
                return None
            self._tails[slug] = (tail, 1)
            return tail

    def release(self, slug: str) -> None:
        """Drop one viewer; stop the tail when nobody is watching."""
        with self._lock:
            entry = self._tails.get(slug)
            if entry is None:
                return
            tail, viewers = entry
            if viewers <= 1:
                self._tails.pop(slug, None)
                tail.stop()
            else:
                self._tails[slug] = (tail, viewers - 1)

    def stop_all(self) -> None:
        with self._lock:
            entries = list(self._tails.values())
            self._tails.clear()
        for tail, _viewers in entries:
            tail.stop()


def snapshot_lines(tail: LogTail) -> list[str]:
    try:
        return tail.recent(SNAPSHOT_LINES)
    except MchostError:
        return []
