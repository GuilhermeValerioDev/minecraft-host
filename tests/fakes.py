"""Shared fakes for web and TUI tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mchost.engine import EngineInfo


class FakeEngine:
    """In-memory stand-in for mchost.engine.Engine."""

    def __init__(self) -> None:
        self.info = EngineInfo("docker", "docker", ("docker", "compose"))
        self.states: dict[str, str] = {"demo": "exited"}
        self.calls: list[tuple] = []

    def state(self, slug: str) -> str:
        return self.states.get(slug, "missing")

    def container_name(self, slug: str) -> str:
        return f"mc-{slug}"

    def is_running(self, slug: str) -> bool:
        return self.state(slug) == "running"

    def started_at(self, slug: str):
        return datetime.now(timezone.utc) - timedelta(seconds=65)

    def running_slugs(self) -> list[str]:
        return [slug for slug, state in self.states.items() if state == "running"]

    def up(self, slug: str) -> None:
        self.states[slug] = "running"
        self.calls.append(("up", slug))

    def down(self, slug: str) -> None:
        self.states[slug] = "exited"
        self.calls.append(("down", slug))

    def exec_capture(self, slug: str, argv) -> str:
        self.calls.append(("exec", slug, list(argv)))
        return "There are 0 of a max of 20 players online."

    def exec(self, slug: str, argv, *, tty: bool = False) -> None:
        self.calls.append(("exec-tty", slug, list(argv)))

    def logs(self, slug: str, *, tail: int = 200, follow: bool = True) -> None:
        pass

    def ping(self) -> bool:
        return True


def wait_for_jobs(state, timeout: float = 5.0) -> None:
    """Block until no active jobs remain, or fail the test."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if state.jobs.active(None):
            time.sleep(0.02)
            continue
        return
    raise AssertionError("background jobs did not finish in time")
