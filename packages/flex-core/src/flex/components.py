"""Component resolution.

The configuration refers to components by short name ("sqlite", "hdf5",
"nextcloud", "levylab.lockin", ...) and this module resolves them to the
actual class. Each group has a fixed list of registries — ``{name:
"module:Class"}`` dicts exported by flex-core itself or by an optional
package (flex-drivers, flex-nextcloud, flex-asana). A registry whose
package isn't installed is simply skipped.

Packages outside this repository, and the apps in ``apps/``, add to a group
through a standard Python entry point in their ``pyproject.toml``::

    [project.entry-points."flex.drivers"]
    pulse_shaper = "flex_pulse_shaper.instrument:PulseShaper"

An installed app also announces itself in ``flex.apps`` (see :func:`apps`).
"""

from __future__ import annotations

from importlib import import_module
from importlib.metadata import entry_points
from typing import Any

#: Component group -> registry references, in resolution order.
_REGISTRIES: dict[str, list[str]] = {
    "db": ["flex.db:DB_BACKENDS"],
    "writer": ["flex.datatypes:WRITERS"],
    "storage": ["flex.data:STORAGE", "flex_nextcloud:STORAGE"],
    "comms": ["flex.comms:COMMS", "flex_asana:COMMS"],
    "drivers": ["flex.remote:DRIVERS", "flex_drivers:CATALOG"],
}

#: Which pip package provides a missing component, for error messages.
_PROVIDERS: dict[str, str] = {
    "storage:nextcloud": "flex-nextcloud",
    "comms:asana": "flex-asana",
    "drivers:*": "flex-drivers",
}


class ComponentError(RuntimeError):
    """A named component could not be found or loaded."""


def available(group: str) -> dict[str, str]:
    """Return {name: dotted ref} for every component in ``group`` whose
    providing package is installed: the fixed registries, then entry points
    (``flex.<group>``), which never replace a registered name."""
    result: dict[str, str] = {}
    for ref in _REGISTRIES.get(group, []):
        try:
            registry = load_ref(ref)
        except ComponentError:
            continue  # providing package not installed
        result.update(registry)
    for ep in entry_points(group=f"flex.{group}"):
        result.setdefault(ep.name, ep.value)
    return result


def apps() -> dict[str, dict[str, Any]]:
    """Installed FLEX apps: ``{name: {"title", "description", "module", "guide", "instrument", "port"}}``.
    An app declares itself with a ``flex.apps`` entry point naming such a dict; it is
    started as ``python -m <module>``. ``guide`` is a file in that module telling AI
    agents how to use the app's instruments (optional). ``instrument`` is the class path
    (``module.Class``) of the instrument the app works with, so the dashboard can show
    whether FLEX holds it or has released it to the app (optional). ``port``: where the
    app serves its instrument when it owns the hardware itself (``flex.remote``), or None.
    One that cannot be loaded is left out."""
    found: dict[str, dict[str, str]] = {}
    for ep in entry_points(group="flex.apps"):
        try:
            info = dict(ep.load())
        except Exception:
            continue
        if info.get("module"):
            found[ep.name] = {"title": info.get("title", ep.name),
                              "description": info.get("description", ""), "module": info["module"],
                              "guide": info.get("guide", ""), "instrument": info.get("instrument", ""),
                              "port": int(info["port"]) if info.get("port") else None}
    return found


def launch_app(name: str, config: str | None = None):
    """Start an installed app in its own process, without a console window; ``config``
    is passed on as ``FLEX_CONFIG`` so it finds the same station and data folders."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    info = apps().get(name)
    if info is None:
        raise ComponentError(f"No app '{name}' (installed: {', '.join(sorted(apps())) or 'none'})")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw) if pythonw.exists() else sys.executable
    env = {**os.environ, **({"FLEX_CONFIG": str(config)} if config else {})}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    return subprocess.Popen([exe, "-m", info["module"]], env=env, creationflags=flags,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def resolve(group: str, name: str) -> Any:
    """Load the component registered as ``name`` in ``group``.

    Raises :class:`ComponentError` with an actionable message when missing,
    including which package provides it if known.
    """
    refs = available(group)
    if name in refs:
        return load_ref(refs[name])

    provider = _PROVIDERS.get(f"{group}:{name}") or _PROVIDERS.get(f"{group}:*")
    hint = f" Install it with: pip install {provider}" if provider else ""
    installed = ", ".join(sorted(refs)) or "none"
    raise ComponentError(
        f"No component '{name}' found for {group} (installed: {installed}).{hint}"
    )


def resolve_driver(name: str) -> type:
    """Load the instrument class for a driver name like ``"levylab.lockin"``.

    A ``"module:Class"`` reference works too, so private driver packages
    need no registration to be used in ``[instruments.*]`` blocks.
    """
    if ":" in name:
        return load_ref(name)
    return resolve("drivers", name)


def load_ref(ref: str) -> Any:
    """Load a dotted reference like ``"flex_asana.comms:AsanaComms"``."""
    module, _, attr = ref.partition(":")
    try:
        obj = import_module(module)
    except ImportError as e:
        raise ComponentError(f"Cannot import '{module}' from reference '{ref}': {e}") from e
    if attr:
        try:
            for part in attr.split("."):
                obj = getattr(obj, part)
        except AttributeError as e:
            raise ComponentError(f"'{module}' has no attribute '{attr}' (from '{ref}')") from e
    return obj
