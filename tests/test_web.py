"""Web dashboard: rendering and lifecycle actions."""

from __future__ import annotations

from fastapi.testclient import TestClient

from mchost.compose import write_compose
from mchost.config import Instance, save_instance
from mchost.paths import Layout
from mchost.web.app import create_app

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


def test_dashboard_lists_instances(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.get("/")
    assert response.status_code == 200
    text = response.text
    assert "Demo" in text
    assert "Fabric" in text
    assert "1.20.4" in text
    assert 'href="/i/demo"' in text


def test_instance_page_shows_overview(tmp_path):
    client, fake, _state = make_host(tmp_path)
    response = client.get("/i/demo")
    assert response.status_code == 200
    assert 'hx-post="/i/demo/start"' in response.text
    assert 'hx-post="/i/demo/stop"' in response.text
    assert "exited" in response.text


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


def test_detail_fragment(tmp_path):
    client, fake, _state = make_host(tmp_path)
    fake.states["demo"] = "running"
    response = client.get("/fragments/detail/demo")
    assert response.status_code == 200
    assert 'id="detail-pane"' in response.text
    # started_at is 65 seconds ago in the fake engine
    assert "up 00:01:05" in response.text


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


def test_empty_host_shows_hint(tmp_path):
    client, _fake, _state = make_host(tmp_path, names=())
    response = client.get("/")
    assert response.status_code == 200
    assert "No instances yet" in response.text
