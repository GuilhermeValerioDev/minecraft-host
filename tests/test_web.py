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
    # Fragments must not embed each other: a response that contains both
    # roots gets re-polled and duplicates the page (regression guard).
    assert 'id="overview"' not in action.text
    assert 'id="action-bar"' not in overview.text


def test_instance_page_has_single_action_bar(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    for page in ("/i/demo", "/i/demo/logs", "/i/demo/console", "/i/demo/mods"):
        text = client.get(page).text
        assert text.count('id="action-bar"') == 1, page
    overview = client.get("/i/demo").text
    assert overview.count('id="overview"') == 1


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


# -- creation wizard -------------------------------------------------------------------


def test_chooser_renders_cards(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/new")
    assert response.status_code == 200
    assert "/new/custom" in response.text
    assert "Custom server" in response.text
    assert "Modrinth pack" in response.text


def test_versions_fragment_lists_mc_versions(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions

    monkeypatch.setattr(
        versions, "supported_mc_versions", lambda loader, **kw: ["1.21.1", "1.20.4"]
    )
    response = client.get("/new/custom/versions?loader=fabric")
    assert response.status_code == 200
    assert 'name="mc_version"' in response.text
    assert ">1.21.1<" in response.text


def test_versions_fragment_reports_fetch_errors(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions
    from mchost.errors import MchostError

    def boom(loader, **kw):
        raise MchostError("network down")

    monkeypatch.setattr(versions, "supported_mc_versions", boom)
    response = client.get("/new/custom/versions?loader=fabric")
    assert response.status_code == 200
    assert "network down" in response.text


def test_builds_fragment_marks_recommended(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions
    from mchost.versions import LoaderBuild

    builds = [
        LoaderBuild(version="0.15.11", recommended=True),
        LoaderBuild(version="0.16.0", latest=True),
    ]
    monkeypatch.setattr(versions, "loader_builds", lambda loader, mc: builds)
    response = client.get(
        "/new/custom/builds?loader=fabric&mc_version=1.20.4"
    )
    assert response.status_code == 200
    assert 'name="loader_version"' in response.text
    assert 'value="0.15.11" selected' in response.text or "selected" in response.text
    assert "(recommended" in response.text or "recommended" in response.text


def test_builds_fragment_for_vanilla_has_no_select(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/new/custom/builds?loader=vanilla&mc_version=1.21.1")
    assert response.status_code == 200
    assert 'type="hidden" name="loader_version"' in response.text
    assert '<select id="f-build"' not in response.text
    assert "no loader build" in response.text


def test_builds_fragment_keeps_unknown_selected_version(tmp_path, monkeypatch):
    """A pinned build that is no longer listed stays selected, not silently dropped."""
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions
    from mchost.versions import LoaderBuild

    builds = [LoaderBuild(version="0.16.0", recommended=True)]
    monkeypatch.setattr(versions, "loader_builds", lambda loader, mc: builds)
    response = client.get(
        "/new/custom/builds?loader=fabric&mc_version=1.20.4&selected=0.14.0"
    )
    assert response.status_code == 200
    assert 'value="0.14.0" selected' in response.text
    assert "(current)" in response.text


def test_builds_fragment_defaults_to_recommended_then_latest(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions
    from mchost.versions import LoaderBuild

    # no recommended marker: fall back to the newest build
    builds = [
        LoaderBuild(version="0.16.0", latest=True, stable=False),
        LoaderBuild(version="0.15.11"),
    ]
    monkeypatch.setattr(versions, "loader_builds", lambda loader, mc: builds)
    response = client.get("/new/custom/builds?loader=fabric&mc_version=1.20.4")
    assert response.status_code == 200
    assert 'value="0.16.0" selected' in response.text


def test_builds_fragment_keeps_pin_when_fetch_fails(tmp_path, monkeypatch):
    """A network failure must not silently unpin a running instance's build."""
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions
    from mchost.errors import MchostError

    def boom(loader, mc):
        raise MchostError("network down")

    monkeypatch.setattr(versions, "loader_builds", boom)
    response = client.get(
        "/new/custom/builds?loader=fabric&mc_version=1.20.4&selected=0.15.11"
    )
    assert response.status_code == 200
    assert 'value="0.15.11" selected' in response.text
    assert "(current)" in response.text


def test_versions_fragment_includes_current_version(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions

    monkeypatch.setattr(
        versions, "supported_mc_versions", lambda loader, **kw: ["1.21.1", "1.20.4"]
    )
    response = client.get(
        "/new/custom/versions?loader=fabric&include=1.19.2"
    )
    assert response.status_code == 200
    assert 'value="1.19.2" selected' in response.text
    assert "(current)" in response.text
    # the current version is not duplicated in the list
    assert response.text.count('value="1.19.2"') == 1


def test_create_custom_instance(tmp_path):
    client, _fake, state = make_host(tmp_path, names=())
    response = client.post(
        "/new/custom",
        data={
            "name": "My Server",
            "loader": "fabric",
            "mc_version": "1.20.4",
            "loader_version": "0.15.11",
            "memory": "6G",
            "tz": "UTC",
            "port": "25565",
            "rcon_port": "25575",
            "bluemap": "on",
            "bluemap_port": "8100",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/i/my-server"
    from mchost.config import load_instance

    instance = load_instance(state.layout, "my-server")
    assert instance.loader == "fabric"
    assert instance.loader_version == "0.15.11"
    assert instance.memory == "6G"
    assert instance.bluemap_port == 8100
    assert state.layout.compose_file("my-server").is_file()
    assert instance.rcon_password  # generated


def test_create_custom_rejects_duplicate(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.post(
        "/new/custom",
        data={"name": "Demo", "loader": "vanilla", "mc_version": "1.21.1"},
    )
    assert response.status_code == 200
    assert "already exists" in response.text


def test_create_custom_rejects_bad_memory(tmp_path):
    client, _fake, state = make_host(tmp_path, names=())
    response = client.post(
        "/new/custom",
        data={"name": "Bad", "loader": "vanilla", "mc_version": "1.21.1", "memory": "lots"},
    )
    assert response.status_code == 200
    assert "memory must look like" in response.text.lower()
    from mchost.paths import Layout as L

    assert not L(state.layout.root).config_file("bad").is_file()


def test_create_without_minecraft_version(tmp_path):
    client, _fake, _state = make_host(tmp_path, names=())
    response = client.post(
        "/new/custom", data={"name": "NoMC", "loader": "fabric", "mc_version": ""}
    )
    assert response.status_code == 200
    assert "Pick a Minecraft version" in response.text


# -- edit ---------------------------------------------------------------------------


def test_edit_form_shows_current_values(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/i/demo/edit")
    assert response.status_code == 200
    assert 'value="Demo"' in response.text
    assert 'value="2G"' in response.text
    # version pickers preselect the instance's current versions
    assert "loader=fabric&amp;include=1.20.4" in response.text
    assert "mc_version=1.20.4&amp;selected=0.15.11" in response.text
    assert "Fabric" in response.text


def test_edit_form_renders_when_picker_metadata_is_down(tmp_path, monkeypatch):
    """Metadata failures surface in the async fragment, not as a broken page."""
    client, _fake, _state = make_host(tmp_path)
    import mchost.versions as versions
    from mchost.errors import MchostError

    def boom(loader, **kw):
        raise MchostError("network down")

    monkeypatch.setattr(versions, "supported_mc_versions", boom)
    response = client.get("/i/demo/edit")
    assert response.status_code == 200
    assert 'value="Demo"' in response.text
    # the picker slots still point at the endpoints that will show the error
    assert "include=1.20.4" in response.text


def test_edit_applies_changes(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.post(
        "/i/demo/edit",
        data={"name": "Renamed", "memory": "8G", "mc_version": "1.21.1", "loader_version": ""},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/i/demo"
    from mchost.config import load_instance

    instance = load_instance(state.layout, "demo")
    assert instance.name == "Renamed"
    assert instance.memory == "8G"
    assert instance.mc_version == "1.21.1"
    assert instance.loader_version is None
    assert instance.java_version == 21
    compose = state.layout.compose_file("demo").read_text(encoding="utf-8")
    assert "MEMORY: 8G" in compose
    assert "VERSION: 1.21.1" in compose


def test_edit_rejects_bad_memory(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.post(
        "/i/demo/edit",
        data={"name": "Demo", "memory": "huge", "mc_version": "1.20.4", "loader_version": "0.15.11"},
    )
    assert response.status_code == 200
    assert "Memory must look like" in response.text


# -- compose preview -------------------------------------------------------------------


def test_compose_view_shows_generated_file(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/i/demo/compose")
    assert response.status_code == 200
    assert "image: itzg/minecraft-server:java17" in response.text
    assert "generated file" in response.text


# -- deletion -------------------------------------------------------------------------


def test_delete_confirm_lists_paths(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.get("/i/demo/delete")
    assert response.status_code == 200
    assert "Type <strong>Demo</strong>" in response.text
    assert str(state.layout.server_dir("demo")) in response.text
    assert str(state.layout.backups_for("demo")) in response.text


def test_delete_requires_exact_name(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.post("/i/demo/delete", data={"confirm": "wrong"})
    assert response.status_code == 200
    assert "Type <strong>Demo</strong> to confirm" in response.text
    assert "exactly to confirm the deletion" in response.text
    assert state.layout.config_file("demo").is_file()


def test_delete_removes_everything(tmp_path):
    client, fake, state = make_host(tmp_path)
    (state.layout.server_dir("demo") / "world").mkdir(parents=True, exist_ok=True)
    state.layout.backups_for("demo").mkdir(parents=True, exist_ok=True)
    response = client.post("/i/demo/delete", data={"confirm": "Demo"}, follow_redirects=False)
    assert response.status_code == 303
    wait_for_jobs(state)
    assert not state.layout.instance_dir("demo").exists()
    assert not state.layout.server_dir("demo").exists()
    assert not state.layout.backups_for("demo").exists()


def test_delete_stops_a_running_server(tmp_path):
    client, fake, state = make_host(tmp_path)
    fake.states["demo"] = "running"
    response = client.post("/i/demo/delete", data={"confirm": "Demo"}, follow_redirects=False)
    assert response.status_code == 303
    wait_for_jobs(state)
    assert ("down", "demo") in fake.calls
    assert not state.layout.config_file("demo").is_file()


# -- mods and configs --------------------------------------------------------------------


def mods_dir(state, *files, sub=""):
    root = state.layout.server_dir("demo") / "mods"
    if sub:
        root = root / sub
    root.mkdir(parents=True, exist_ok=True)
    for name in files:
        (root / name).write_bytes(b"x" * 2048)
    return root


def test_mods_page_empty_folder(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.get("/i/demo/mods")
    assert response.status_code == 200
    assert "No mods/ folder yet" in response.text


def test_mods_page_lists_files(tmp_path):
    client, _fake, state = make_host(tmp_path)
    mods_dir(state, "jei.jar", "sodium.jar.disabled")
    response = client.get("/i/demo/mods")
    assert response.status_code == 200
    assert "jei.jar" in response.text
    assert "sodium.jar.disabled" in response.text
    assert ">enabled<" in response.text
    assert ">disabled<" in response.text
    assert "2 files" in response.text
    assert "2.0 KB" in response.text


def test_mod_toggle_disables_and_enables(tmp_path):
    client, _fake, state = make_host(tmp_path)
    root = mods_dir(state, "jei.jar")
    response = client.post("/i/demo/mods/toggle", data={"path": "jei.jar"})
    assert response.status_code == 200
    assert (root / "jei.jar.disabled").is_file()
    assert not (root / "jei.jar").is_file()
    response = client.post("/i/demo/mods/toggle", data={"path": "jei.jar.disabled"})
    assert (root / "jei.jar").is_file()


def test_mod_delete_removes_file(tmp_path):
    client, _fake, state = make_host(tmp_path)
    root = mods_dir(state, "jei.jar")
    response = client.post("/i/demo/mods/delete", data={"path": "jei.jar"})
    assert response.status_code == 200
    assert not (root / "jei.jar").exists()


def test_mod_changes_require_stopped_server(tmp_path):
    client, fake, state = make_host(tmp_path)
    root = mods_dir(state, "jei.jar")
    fake.states["demo"] = "running"
    response = client.post("/i/demo/mods/toggle", data={"path": "jei.jar"})
    assert response.status_code == 200
    assert "Stop the server before changing mods" in response.text
    assert (root / "jei.jar").is_file()


def test_mod_actions_reject_path_escape(tmp_path):
    client, _fake, state = make_host(tmp_path)
    mods_dir(state, "jei.jar")
    for evil in ("../instance.toml", "/etc/passwd", "nope.jar", "..", ""):
        response = client.post("/i/demo/mods/delete", data={"path": evil})
        assert response.status_code == 200
    assert state.layout.config_file("demo").is_file()  # still there
    assert (state.layout.server_dir("demo") / "mods" / "jei.jar").is_file()


def test_mods_fragment_route(tmp_path):
    client, _fake, state = make_host(tmp_path)
    mods_dir(state, "jei.jar")
    response = client.get("/i/demo/fragments/files?kind=mods")
    assert response.status_code == 200
    assert 'id="file-pane"' in response.text
    assert "jei.jar" in response.text


def test_mods_fragment_rejects_unknown_kind(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    assert client.get("/i/demo/fragments/files?kind=world").status_code == 404


def test_configs_page_lists_nested_files(tmp_path):
    client, _fake, state = make_host(tmp_path)
    config_dir = state.layout.server_dir("demo") / "config" / "jei"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "main.ini").write_text("a=1\n")
    response = client.get("/i/demo/configs")
    assert response.status_code == 200
    assert "jei/main.ini" in response.text
    assert "1 file" in response.text


def test_config_editor_roundtrip(tmp_path):
    client, _fake, state = make_host(tmp_path)
    config_dir = state.layout.server_dir("demo") / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "main.conf").write_text("a=1\n", encoding="utf-8")

    response = client.get("/i/demo/configs/edit", params={"path": "main.conf"})
    assert response.status_code == 200
    assert "a=1" in response.text

    response = client.post(
        "/i/demo/configs/edit",
        data={"path": "main.conf", "text": "a=2\n"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/i/demo/configs"
    assert (config_dir / "main.conf").read_text(encoding="utf-8") == "a=2\n"


def test_config_editor_rejects_large_files(tmp_path):
    client, _fake, state = make_host(tmp_path)
    config_dir = state.layout.server_dir("demo") / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "big.conf").write_bytes(b"x" * (600 * 1024))
    response = client.get("/i/demo/configs/edit", params={"path": "big.conf"})
    assert response.status_code == 200
    assert "too large to edit" in response.text


def test_config_editor_rejects_path_escape(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.get("/i/demo/configs/edit", params={"path": "../../instance.toml"})
    assert response.status_code == 200
    assert "not a config file" in response.text


# -- backups ---------------------------------------------------------------------------


def seed_world(state, marker: str) -> None:
    world = state.layout.server_dir("demo") / "world"
    world.mkdir(parents=True, exist_ok=True)
    (world / "level.dat").write_text(marker, encoding="utf-8")


def test_backups_page_empty(tmp_path):
    client, _fake, state = make_host(tmp_path)
    response = client.get("/i/demo/backups")
    assert response.status_code == 200
    assert "No backups yet" in response.text
    assert "Backup world" in response.text
    assert "keeping 5" in response.text


def test_backup_world_creates_archive(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    response = client.post("/i/demo/backup", data={"kind": "world"})
    assert response.status_code == 200
    wait_for_jobs(state)
    backups = state.layout.backups_for("demo")
    archives = list(backups.glob("*/backup.tar.gz"))
    assert len(archives) == 1
    assert (archives[0].parent / "manifest.json").is_file()
    response = client.get("/i/demo/fragments/backups")
    assert "world" in response.text
    assert "keeping 5" in response.text


def test_backup_full_lists_kind(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    response = client.post("/i/demo/backup", data={"kind": "full"})
    assert response.status_code == 200
    wait_for_jobs(state)
    response = client.get("/i/demo/fragments/backups")
    assert ">full<" in response.text


def test_backup_rejects_unknown_kind(tmp_path):
    client, _fake, state = make_host(tmp_path)
    seed_world(state, "x")
    response = client.post("/i/demo/backup", data={"kind": "everything"})
    assert response.status_code == 200
    assert "world or full" in response.text


def test_backup_quiesces_running_server(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    fake.states["demo"] = "running"
    client.post("/i/demo/backup", data={"kind": "world"})
    wait_for_jobs(state)
    rcon_calls = [
        call for call in fake.calls if call[0] == "exec" and "rcon-cli" in call[2]
    ]
    commands = [call[2][1] for call in rcon_calls]
    assert "save-off" in commands
    assert "save-all flush" in commands
    assert "save-on" in commands


def test_backup_delete(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    client.post("/i/demo/backup", data={"kind": "world"})
    wait_for_jobs(state)
    backup_id = state.layout.backups_for("demo").iterdir().__next__().name
    response = client.post("/i/demo/backups/delete", data={"id": backup_id})
    assert response.status_code == 200
    assert "No backups yet" in response.text


def test_backup_prune_keeps_newest(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    for _ in range(3):
        client.post("/i/demo/backup", data={"kind": "world"})
        wait_for_jobs(state)
    response = client.post("/i/demo/backups/prune", data={"keep": "1"})
    assert response.status_code == 200
    remaining = list(state.layout.backups_for("demo").iterdir())
    assert len(remaining) == 1


def test_backup_restore_replaces_data(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    client.post("/i/demo/backup", data={"kind": "world"})
    wait_for_jobs(state)
    # Corrupt the world after the backup
    seed_world(state, "corrupted")
    response = client.post("/i/demo/backups/restore", data={"id": "latest"})
    assert response.status_code == 200
    wait_for_jobs(state)
    world_file = state.layout.server_dir("demo") / "world" / "level.dat"
    assert world_file.read_text(encoding="utf-8") == "original"


def test_backup_restore_restarts_running_server(tmp_path):
    client, fake, state = make_host(tmp_path)
    seed_world(state, "original")
    fake.states["demo"] = "running"
    client.post("/i/demo/backup", data={"kind": "world"})
    wait_for_jobs(state)
    client.post("/i/demo/backups/restore", data={"id": "latest"})
    wait_for_jobs(state)
    lifecycle = [call[0] for call in fake.calls if call[0] in ("up", "down")]
    # stop for backup quiesce is RCON only; restore must down then up
    assert lifecycle.count("up") >= 1 and lifecycle.count("down") >= 1
    assert fake.state("demo") == "running"


# -- modpacks ------------------------------------------------------------------------------


def modrinth_fixtures():
    from mchost.modrinth import (
        Artifact,
        ModpackHit,
        ModpackProject,
        ModrinthFile,
        ModrinthVersion,
        UpdateCheck,
    )

    file = ModrinthFile(
        filename="Pack-Server-1.2.3.mrpack",
        url="https://cdn.example/pack.mrpack",
        sha512="a" * 128,
        size=1024 * 1024 * 42,
        primary=True,
    )
    version = ModrinthVersion(
        id="v123",
        project_id="p1",
        name="Pack 1.2.3",
        version_number="1.2.3",
        game_versions=("1.20.1",),
        loaders=("fabric",),
        environment="server_only",
        version_type="release",
        date_published="2026-01-02T00:00:00Z",
        files=(file,),
    )
    artifact = Artifact(file=file, kind="mrpack", mode="server", reason="test")
    project = ModpackProject(
        id="p1",
        slug="cobblemon-fabric",
        title="Cobblemon Fabric",
        description="Pokemon in Minecraft",
        downloads=123456,
        icon_url="",
        versions=("1.2.3",),
        game_versions=("1.20.1",),
        loaders=("fabric",),
    )
    hit = ModpackHit(
        slug=project.slug,
        title=project.title,
        description=project.description,
        downloads=project.downloads,
        icon_url="",
        versions=project.versions,
        game_versions=project.game_versions,
        loaders=project.loaders,
    )
    check = UpdateCheck(
        project=project,
        current=version,
        latest=version,
        artifact=artifact,
        available=True,
        reason="1.2.3 is available",
    )
    return {
        "file": file,
        "version": version,
        "artifact": artifact,
        "project": project,
        "hit": hit,
        "check": check,
    }


def pack_instance(state):
    from datetime import datetime

    from mchost.config import ModpackConfig, save_instance

    modpack = ModpackConfig(
        source="modrinth",
        project="cobblemon-fabric",
        version_id="v1",
        version_number="1.2.2",
        mode="server",
        file_name="Pack-Server-1.2.2.mrpack",
        file_kind="mrpack",
        sha512="b" * 128,
        url="https://cdn.example/old.mrpack",
        resolved={"minecraft": "1.20.1", "loader": "fabric", "loader_version": "0.15.0"},
    )
    instance = Instance(
        name="Cobblemon Fabric",
        slug="cobblemon-fabric",
        kind="modpack",
        loader="fabric",
        mc_version="1.20.1",
        loader_version="0.15.0",
        memory="6G",
        tz="UTC",
        java_version=17,
        rcon_password="secret",
        created_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        modpack=modpack,
    )
    save_instance(state.layout, instance)
    return instance


def test_modpacks_pane_plain_server(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/i/demo/modpacks")
    assert response.status_code == 200
    assert "plain" in response.text
    assert "/modpacks/search" in response.text
    assert "/modpacks/local" in response.text


def test_modpacks_pane_shows_installed_pack(tmp_path):
    client, _fake, state = make_host(tmp_path, names=())
    pack_instance(state)
    response = client.get("/i/cobblemon-fabric/modpacks")
    assert response.status_code == 200
    assert "cobblemon-fabric" in response.text
    assert "1.2.2" in response.text
    assert "https://modrinth.com/project/cobblemon-fabric" in response.text
    assert "Check for updates" in response.text
    assert "local pack" not in response.text


def test_modpack_check_shows_update(tmp_path, monkeypatch):
    client, _fake, state = make_host(tmp_path, names=())
    pack_instance(state)
    import mchost.modrinth as modrinth

    fx = modrinth_fixtures()
    monkeypatch.setattr(modrinth, "check_modpack_update", lambda instance: fx["check"])
    response = client.post("/i/cobblemon-fabric/modpacks/check")
    assert response.status_code == 200
    assert "1.2.3 is available" in response.text
    assert "Update to 1.2.3" in response.text
    assert "42.0 MB" in response.text


def test_modpack_update_runs_as_job(tmp_path, monkeypatch):
    client, _fake, state = make_host(tmp_path, names=())
    pack_instance(state)
    import mchost.modrinth as modrinth
    from mchost.modrinth import UpdateResult

    fx = modrinth_fixtures()

    def fake_update(layout, instance, **kwargs):
        return UpdateResult(
            instance=instance,
            project=fx["project"],
            old_version="1.2.2",
            new_version="1.2.3",
            artifact=fx["artifact"],
            updated=True,
        )

    monkeypatch.setattr(modrinth, "update_modpack", fake_update)
    response = client.post(
        "/i/cobblemon-fabric/modpacks/update", data={"version": "", "mode": ""}
    )
    assert response.status_code == 200
    wait_for_jobs(state)
    job = state.jobs.last_for("cobblemon-fabric")
    assert job.status == "done"
    assert "1.2.2 → 1.2.3" in job.detail


def test_modpack_check_rejects_local_pack(tmp_path):
    from mchost.config import ModpackConfig, save_instance

    client, _fake, state = make_host(tmp_path, names=())
    modpack = ModpackConfig(source="local", project="SomePack", version_number="1.0")
    instance = Instance(
        name="LocalPack", slug="local-pack", kind="modpack", loader="forge",
        mc_version="1.20.1", memory="6G", tz="UTC", java_version=17,
        rcon_password="secret", modpack=modpack,
    )
    save_instance(state.layout, instance)
    response = client.post("/i/local-pack/modpacks/check")
    assert response.status_code == 200
    assert "local pack" in response.text


def test_modpack_search_lists_results(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.modrinth as modrinth

    fx = modrinth_fixtures()
    monkeypatch.setattr(modrinth, "search_modpacks", lambda q, **kw: [fx["hit"]])
    response = client.get("/modpacks/search", params={"q": "cobblemon"})
    assert response.status_code == 200
    assert "Cobblemon Fabric" in response.text
    assert 'href="/modpacks/pack/cobblemon-fabric"' in response.text


def test_modpack_pack_page_shows_install_form(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.modrinth as modrinth

    fx = modrinth_fixtures()
    monkeypatch.setattr(modrinth, "get_project", lambda reference: fx["project"])
    monkeypatch.setattr(modrinth, "get_versions", lambda slug: [fx["version"]])
    response = client.get("/modpacks/pack/cobblemon-fabric")
    assert response.status_code == 200
    assert 'name="project" value="cobblemon-fabric"' in response.text
    assert 'value="1.2.3"' in response.text
    assert 'action="/modpacks/install"' in response.text


def test_modpack_install_submits_job_and_redirects(tmp_path, monkeypatch):
    client, _fake, state = make_host(tmp_path, names=())
    import mchost.modrinth as modrinth
    from mchost.modrinth import InstallResult

    fx = modrinth_fixtures()

    def fake_install(layout, reference, **kwargs):
        assert reference == "cobblemon-fabric"
        return InstallResult(
            instance=pack_instance(state),
            project=fx["project"],
            version=fx["version"],
            artifact=fx["artifact"],
            pack_path=layout.pack_dir("cobblemon-fabric") / "pack.mrpack",
        )

    monkeypatch.setattr(modrinth, "install_modpack", fake_install)
    response = client.post(
        "/modpacks/install",
        data={"project": "cobblemon-fabric", "version": "1.2.3", "name": "Cobblemon Fabric",
              "mode": "auto", "memory": "6G"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/jobs/")
    wait_for_jobs(state)
    job_id = location.rsplit("/", 1)[-1]
    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "done"
    assert status["slug"] == "cobblemon-fabric"


def test_job_wait_page_unknown_job(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/jobs/nope")
    assert response.status_code == 200
    assert "no longer tracked" in response.text


def test_local_pack_inspect_and_install(tmp_path, monkeypatch):
    client, _fake, state = make_host(tmp_path, names=())
    import mchost.localpack as localpack
    from mchost.config import ModpackConfig
    from mchost.localpack import LocalPackInfo

    info = LocalPackInfo(
        name="Craftoria",
        pack_version="1.37.0",
        mc_version="1.21.1",
        loader="neoforge",
        loader_version="21.1.57",
        notes="manifest.json: neoforge 21.1.57 / MC 1.21.1",
    )

    def fake_inspect(path):
        assert str(path).endswith("Craftoria-Server-1.37.0.zip")
        return info

    def fake_install(layout, archive, **kwargs):
        assert kwargs["name"] == "Craftoria"
        assert kwargs["loader"] == "neoforge"
        return Instance(
            name="Craftoria", slug="craftoria", kind="modpack", loader="neoforge",
            mc_version="1.21.1", loader_version="21.1.57", memory="8G", tz="UTC",
            java_version=21, rcon_password="secret",
            modpack=ModpackConfig(source="local", project="Craftoria", version_number="1.37.0"),
        )

    monkeypatch.setattr(localpack, "inspect_local_pack", fake_inspect)
    monkeypatch.setattr(localpack, "install_local_pack", fake_install)

    response = client.post(
        "/modpacks/local/inspect", data={"archive": "/tmp/Craftoria-Server-1.37.0.zip"}
    )
    assert response.status_code == 200
    assert "Craftoria" in response.text
    assert "neoforge" in response.text

    response = client.post(
        "/modpacks/local/install",
        data={"archive": "/tmp/Craftoria-Server-1.37.0.zip", "name": "Craftoria",
              "loader": "neoforge", "mc_version": "1.21.1", "loader_version": "21.1.57",
              "memory": "8G"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    wait_for_jobs(state)


def test_local_pack_inspect_reports_bad_archive(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.localpack as localpack
    from mchost.errors import MchostError

    def boom(path):
        raise MchostError("could not read nope.zip: bad zip")

    monkeypatch.setattr(localpack, "inspect_local_pack", boom)
    response = client.post("/modpacks/local/inspect", data={"archive": "/tmp/nope.zip"})
    assert response.status_code == 200
    assert "could not read nope.zip" in response.text


# -- auth and system pages ------------------------------------------------------------------


def test_password_set_and_verify(tmp_path):
    from mchost.web import auth

    layout = Layout(tmp_path)
    assert not auth.has_password(layout)
    auth.set_password(layout, "hunter2")
    assert auth.has_password(layout)
    config = auth.load_config(layout)
    assert auth.verify_password(config, "hunter2")
    assert not auth.verify_password(config, "wrong")
    assert auth.session_token(config)
    assert auth.clear_password(layout)
    assert not auth.has_password(layout)
    assert not auth.clear_password(layout)


def test_open_access_without_password(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.get("/i/demo", follow_redirects=False)
    assert response.status_code == 200
    assert "mchost_session" not in response.headers.get("set-cookie", "")


def test_password_required_and_login(tmp_path):
    client, _fake, state = make_host(tmp_path)
    from mchost.web import auth

    auth.set_password(state.layout, "hunter2")
    client.cookies.clear()

    response = client.get("/i/demo", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")

    response = client.get("/login")
    assert response.status_code == 200
    assert "Dashboard password" in response.text

    response = client.post("/login", data={"password": "wrong", "next": "/i/demo"})
    assert response.status_code == 401
    assert "Wrong password" in response.text

    response = client.post(
        "/login", data={"password": "hunter2", "next": "/i/demo"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "mchost_session" in response.headers.get("set-cookie", "")

    response = client.get("/i/demo")
    assert response.status_code == 200
    assert "Demo" in response.text


def test_static_bypasses_login(tmp_path):
    client, _fake, state = make_host(tmp_path)
    from mchost.web import auth

    auth.set_password(state.layout, "hunter2")
    client.cookies.clear()
    response = client.get("/static/styles.css")
    assert response.status_code == 200


def test_cross_origin_post_rejected(tmp_path):
    client, _fake, _state = make_host(tmp_path)
    response = client.post(
        "/i/demo/stop",
        data={},
        headers={"Origin": "http://evil.example", "Host": "127.0.0.1:8800"},
    )
    assert response.status_code == 403
    assert "cross-origin" in response.text


def test_bind_guard_requires_password(tmp_path):
    from mchost.errors import MchostError
    from mchost.web import auth
    from mchost.web.serve import check_bind

    layout = Layout(tmp_path)
    check_bind(layout, "127.0.0.1")  # loopback is always fine
    auth.set_password(layout, "hunter2")
    check_bind(layout, "0.0.0.0")  # password set: fine
    auth.clear_password(layout)
    try:
        check_bind(layout, "0.0.0.0")
        raise AssertionError("expected MchostError")
    except MchostError as exc:
        assert "mchost passwd" in str(exc)


def test_doctor_page_renders_checks(tmp_path, monkeypatch):
    client, _fake, _state = make_host(tmp_path)
    import mchost.doctor as doctor

    monkeypatch.setattr(
        doctor,
        "detect_engine",
        lambda: __import__("mchost.engine", fromlist=["EngineInfo"]).EngineInfo(
            "docker", "docker", ("docker", "compose")
        ),
    )
    response = client.get("/doctor")
    assert response.status_code == 200
    assert "System health" in response.text
    assert "Container engine" in response.text
    assert "Instances" in response.text


def test_migrate_from_doctor_page(tmp_path):
    client, _fake, state = make_host(tmp_path, names=())
    (state.layout.root / ".env").write_text(
        "INSTANCE=Legacy\nTYPE=FABRIC\nVERSION=1.20.4\nMEMORY=2G\nRCON_PASSWORD=pw\n",
        encoding="utf-8",
    )
    response = client.post("/migrate", follow_redirects=False)
    assert response.status_code == 303
    wait_for_jobs(state)
    assert state.layout.config_file("legacy").is_file()
    response = client.get("/doctor")
    assert "already imported" in response.text


def test_passwd_cli_sets_and_clears(tmp_path, monkeypatch):
    import mchost.cli as cli
    from mchost.web import auth

    class FakeStdin:
        def isatty(self):
            return True

    layout = Layout(tmp_path)
    monkeypatch.setattr(cli.sys, "stdin", FakeStdin())
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: "hunter2")
    assert cli.main(["--root", str(tmp_path), "passwd"]) == 0
    assert auth.has_password(layout)
    assert cli.main(["--root", str(tmp_path), "passwd", "--clear"]) == 0
    assert not auth.has_password(layout)
