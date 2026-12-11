"""Server lifecycle operations used by the web routes.

These mirror the CLI's ``_start_instance``/``_stop_instance`` so both
interfaces behave identically: one server at a time, compose regenerated
before every start, and file ownership restored after every stop.
"""

from __future__ import annotations

from ..compose import write_compose
from ..config import Instance, resolve_instance
from ..engine import Engine, restore_ownership
from ..errors import MchostError
from ..paths import Layout
from .events import EventHub


def _publish_state(hub: EventHub, engine: Engine, slug: str) -> None:
    try:
        state = engine.state(slug)
    except MchostError:
        state = "unknown"
    hub.publish("state", slug=slug, state=state)


def stop_instance(
    layout: Layout, engine: Engine, instance: Instance, hub: EventHub
) -> str:
    """Stop (compose down) an instance and restore file ownership."""
    state = engine.state(instance.slug)
    if state == "missing":
        return f"{instance.slug} has no container yet."
    engine.down(instance.slug)
    warning = restore_ownership(layout, instance)
    _publish_state(hub, engine, instance.slug)
    if state == "running":
        detail = f"Stopped {instance.name}."
    else:
        detail = f"Removed the {state} container for {instance.slug}."
    if warning:
        detail += f" {warning}"
    return detail


def start_instance(
    layout: Layout,
    engine: Engine,
    instance: Instance,
    hub: EventHub,
    *,
    switch: bool = False,
) -> str:
    """Start an instance, optionally replacing whatever is running."""
    if engine.is_running(instance.slug):
        return f"{instance.slug} is already running."

    others = [slug for slug in engine.running_slugs() if slug != instance.slug]
    if others:
        if not switch:
            names = ", ".join(others)
            raise MchostError(
                f"{names} is already running. mchost runs one server at a "
                "time; switch to this instance to replace it."
            )
        for other_slug in others:
            other = resolve_instance(layout, other_slug)
            stop_instance(layout, engine, other, hub)

    write_compose(layout, instance)
    engine.up(instance.slug)
    _publish_state(hub, engine, instance.slug)
    return f"Started {instance.name}."


def restart_instance(
    layout: Layout,
    engine: Engine,
    instance: Instance,
    hub: EventHub,
    *,
    switch: bool = False,
) -> str:
    """Stop, restore ownership, then start again."""
    stopped = stop_instance(layout, engine, instance, hub)
    started = start_instance(layout, engine, instance, hub, switch=switch)
    if "already running" in started:
        return stopped
    return f"{stopped.rstrip('.')} — {started}"
