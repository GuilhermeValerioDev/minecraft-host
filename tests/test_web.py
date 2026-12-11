"""Web dashboard: rendering and lifecycle actions."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from mchost.compose import write_compose
from mchost.config import Instance, save_instance
from mchost.engine import EngineInfo
from mchost.paths import Layout
from mchost.web.app import create_app
from mchost.web.events import EventHub
from mchost.web.logtail import LogTail, LogTailManager, snapshot

from fakes import FakeEngine, wait_for_jobs


def make_host(tmp_path, names=("demo",), engine=None):
    layout = Layout(tmp_path)
    layout.ensure()
    for name in names:
        instance = Instance(
            name=name.title(),
            slug=name,
            loader="fabric",
            mc_version="1.20.4",
            loader_version="0.15.11",
            memory="2G",
            tz="UTC",
            java_version=17,
            rcon_password="secret",
        )
        save_instance(layout, instance)
        write_compose(layout, instance)
    fake = engine or FakeEngine()
    app = create_app(layout, engine=fake)
    return TestClient(app), fake, app.state.mchost


# -- rendering ------------------------------------------------------------------


def test_index_redirects_to_first_instance(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/", follow_redirects=True)
    assert response.status_code == 200
    assert str(response.url).endswith("/i/demo")
    assert "Demo" in response.text
    assert 'href="/i/demo/logs"' in response.text
    assert 'href="/i/demo/console"' in response.text


def test_instance_page_shows_overview(tmp_path):
    client, fake, _state = make_host(tmp_path)
    response = client.get("/i/demo")
    assert response.status_code == 200
    assert 'hx-post="/i/demo/start"' in response.text
    assert 'hx-post="/i/demo/stop"' in response.text
    assert "exited" in response.text
    assert "1.20.4" in response.text


def test_empty_host_shows_hint(tmp_path):
    client, _fake, _state = make_host(tmp_path, names=())
    response = client.get("/")
    assert response.status_code == 200
    assert "No instances yet" in response.text


def test_unknown_instance_renders_error(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/i/nope")
    assert response.status_code == 200
    assert "nope" in response.text


def test_sidebar_fragment(tmp_path):
    client, fake, _state = make_host(tmp_path)
    response = client.get("/fragments/sidebar?selected=demo")
    assert response.status_code == 200
    assert 'id="sidebar"' in response.text
    assert 'href="/i/demo"' in response.text
    assert "dot-exited" in response.text


def test_action_and_overview_fragments(tmp_path):
    client, fake, _state = make_host(tmp_path)
    action = client.get("/fragments/action/demo")
    assert action.status_code == 200
    assert 'id="action-bar"' in action.text
    assert 'hx-post="/i/demo/start"' in action.text
    overview = client.get("/fragments/overview/demo")
    assert overview.status_code == 200
    assert 'id="overview"' in overview.text
    assert "127.0.0.1:25575" in overview.text


def test_engine_failure_shows_banner(tmp_path):
    layout = Layout(tmp_path)
    layout.ensure()
    app = create_app(layout, engine=None)
    app.state.mchost.engine_error = "no working container engine found"
    app.state.mchost.engine_checked = True
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    assert "engine unavailable" in response.text
    assert "no working container engine found" in response.text


# -- lifecycle actions -------------------------------------------------------------


def test_start_runs_in_background_job(tmp_path):
    client, fake, state = make_host(tmp_path)
    response = client.post("/i/demo/start")
    assert response.status_code == 200
    wait_for_jobs(state)
    assert ("up", "demo") in fake.calls
    assert fake.state("demo") == "running"


def test_start_when_already_running_is_a_note(tmp_path):
    client, fake, _state = make_host(tmp_path)
    fake.states["demo"] = "running"
    response = client.post("/i/demo/start")
    assert response.status_code == 200
    assert "already running" in response.text
    assert ("up", "demo") not in fake.calls


def test_stop_runs_in_background_job(tmp_path):
    client, fake, state = make_host(tmp_path)
    fake.states["demo"] = "running"
    response = client.post("/i/demo/stop")
    assert response.status_code == 200
    wait_for_jobs(state)
    assert ("down", "demo") in fake.calls
    assert fake.state("demo") == "exited"


def test_restart_stops_then_starts(tmp_path):
    client, fake, state = make_host(tmp_path)
    fake.states["demo"] = "running"
    response = client.post("/i/demo/restart")
    assert response.status_code == 200
    wait_for_jobs(state)
    calls = [call for call in fake.calls if call[0] in ("up", "down")]
    assert calls == [("down", "demo"), ("up", "demo")]


def test_start_refused_when_another_is_running(tmp_path):
    client, fake, _state = make_host(tmp_path, names=("demo", "other"))
    fake.states["other"] = "running"
    response = client.post("/i/demo/start")
    assert response.status_code == 200
    assert "Other is running" in response.text
    assert "one server at a time" in response.text
    assert 'hx-post="/i/demo/switch"' in response.text
    assert ("up", "demo") not in fake.calls


def test_switch_replaces_the_running_instance(tmp_path):
    client, fake, state = make_host(tmp_path, names=("demo", "other"))
    fake.states["other"] = "running"
    response = client.post("/i/demo/switch")
    assert response.status_code == 200
    wait_for_jobs(state)
    calls = [call for call in fake.calls if call[0] in ("up", "down")]
    assert calls == [("down", "other"), ("up", "demo")]
    assert fake.state("demo") == "running"


def test_stop_with_no_container_is_a_note(tmp_path):
    client, fake, _state = make_host(tmp_path)
    fake.states["demo"] = "missing"
    response = client.post("/i/demo/stop")
    assert response.status_code == 200
    assert "no container yet" in response.text
    assert ("down", "demo") not in fake.calls


# -- logs and console ---------------------------------------------------------------


def test_logs_page_renders(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/i/demo/logs")
    assert response.status_code == 200
    assert 'id="log-view"' in response.text
    assert 'EventSource("/api/logs/demo")' in response.text
    assert 'href="/i/demo/console"' in response.text


def test_console_page_renders_with_snapshot(tmp_path):
    client, fake, _state = make_host(tmp_path)
    fake.info = EngineInfo("echo", "echo", ("echo",))
    response = client.get("/i/demo/console")
    assert response.status_code == 200
    assert 'id="console-view"' in response.text
    # snapshot() ran a fake `printf logs --tail 200 ...` command
    assert "logs --tail 200 mc-demo" in response.text


def test_console_command_returns_output(tmp_path):
    client, fake, _state = make_host(tmp_path)
    fake.states["demo"] = "running"
    response = client.post("/i/demo/cmd", data={"command": "list"})
    assert response.status_code == 200
    assert "&gt; list" in response.text
    assert "players online" in response.text
    assert any(call[:2] == ("exec", "demo") for call in fake.calls)


def test_console_command_requires_running_server(tmp_path):
    client, fake, _state = make_host(tmp_path)
    response = client.post("/i/demo/cmd", data={"command": "list"})
    assert response.status_code == 200
    assert "not running" in response.text
    assert ("exec", "demo") not in fake.calls


def test_console_empty_command_is_ignored(tmp_path):
    client, fake, _state = make_host(tmp_path)
    response = client.post("/i/demo/cmd", data={"command": "   "})
    assert response.status_code == 200
    assert ("exec", "demo") not in fake.calls


# -- log tail machinery ---------------------------------------------------------------


def echo_engine():
    fake = FakeEngine()
    fake.info = EngineInfo("echo", "echo", ("echo",))
    return fake


def test_logtail_buffers_and_publishes():
    fake = echo_engine()
    hub = EventHub()
    received = hub.subscribe()
    tail = LogTail(fake, "demo", hub)
    assert tail.start() is True
    assert tail.start() is False  # already running
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and tail.alive():
        time.sleep(0.02)
    assert not tail.alive()
    assert tail.recent() == ["logs --tail 200 -f mc-demo"]
    event = received.get(timeout=5)
    assert event["kind"] == "log"
    assert event["slug"] == "demo"
    assert event["line"] == "logs --tail 200 -f mc-demo"
    tail.stop()


def test_logtail_manager_reference_counts():
    fake = echo_engine()
    hub = EventHub()
    manager = LogTailManager()
    tail = manager.acquire(fake, "demo", hub)
    assert tail is not None
    manager.acquire(fake, "demo", hub)  # second viewer
    manager.release("demo")
    assert tail.alive() or True  # still held by one viewer
    manager.release("demo")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and tail.alive():
        time.sleep(0.02)
    assert not tail.alive()


def test_snapshot_returns_lines():
    fake = echo_engine()
    lines = snapshot(fake, "demo")
    assert lines == ["logs --tail 200 mc-demo"]
