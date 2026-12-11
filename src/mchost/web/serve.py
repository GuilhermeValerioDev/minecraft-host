"""Run the web app behind ``mchost web``."""

from __future__ import annotations

import threading
import webbrowser

import uvicorn

from ..engine import Engine
from ..errors import EngineError
from ..paths import Layout

DEFAULT_PORT = 8800


def serve(
    layout: Layout,
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    open_browser: bool = False,
) -> None:
    """Block while serving the dashboard."""
    from .app import create_app

    engine = None
    try:
        engine = Engine(layout)
    except EngineError:
        pass  # the dashboard shows the banner and still lists instances

    app = create_app(layout, engine=engine)

    if open_browser:
        url = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{port}/"
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=host, port=port, log_level="info")
