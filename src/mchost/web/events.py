"""A tiny thread-safe server-sent-events hub.

Job threads publish events; the SSE route streams them to browsers. A slow
consumer only loses events, never blocks a publisher: the dashboard also
polls every few seconds, so a dropped event just costs a refresh delay.
"""

from __future__ import annotations

import queue
import threading

QUEUE_MAX = 256


class EventHub:
    """Fan-out of JSON events to SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict]] = []

    def subscribe(self) -> queue.Queue[dict]:
        subscriber: queue.Queue[dict] = queue.Queue(maxsize=QUEUE_MAX)
        with self._lock:
            self._subscribers.append(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue[dict]) -> None:
        with self._lock:
            try:
                self._subscribers.remove(subscriber)
            except ValueError:
                pass

    def publish(self, kind: str, **data: object) -> None:
        """Send one event to every subscriber; never raises."""
        event = {"kind": kind, **data}
        with self._lock:
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(event)
            except queue.Full:
                pass
