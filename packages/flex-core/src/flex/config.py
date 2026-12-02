"""FLEX configuration.

One TOML file (``flex.toml``) describes a PC's whole setup: the instruments
wired to it (``[instruments.*]``) and the settings for every service
(database, storage, data writer, comms, hooks). With no configuration at
all, FLEX still works: SQLite metadata, HDF5 data files, local storage
under the user data directory.

Active configuration resolution order:
    1. explicit path argument
    2. ``$FLEX_CONFIG``
    3. ``./flex.toml``
    4. ``%LOCALAPPDATA%/flex/config.toml`` (per-platform user data dir)
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from platformdirs import user_data_path
from pydantic import BaseModel, ConfigDict, Field

from flex import components
from flex.log import get_logger

if TYPE_CHECKING:
    from flex.events import EventBus

APP_DIR: Path = user_data_path("flex", appauthor=False)
USER_CONFIG: Path = APP_DIR / "config.toml"


def default_data_root() -> Path:
    return APP_DIR / "data"


class _Section(BaseModel):
    """Config section that lets backends define their own extra options."""

    model_config = ConfigDict(extra="allow")

    def options(self) -> dict[str, Any]:
        """Backend-specific options (everything beyond the declared fields)."""
        return dict(self.model_extra or {})


class LabInfo(_Section):
    name: str = ""
    station: str = ""


class DBConfig(_Section):
    backend: str = "sqlite"


class StorageConfig(_Section):
    backend: str = "local"


class DataConfig(_Section):
    writer: str = "hdf5"
    root: Path = Field(default_factory=default_data_root)


class ExpConfig(_Section):
    strict_metadata: bool = False  # a metadata-store failure aborts the experiment


class CommsConfig(_Section):
    backend: str = "none"


class LogsConfig(_Section):
    mirror_to_db: bool = False
    level: str = "WARNING"


class ServerConfig(_Section):
    port: int = 29500  # events published on port + 1
    #: Without a token the station and its runner listen on this PC only. With
    #: one they listen on the network and every request must carry it.
    token: str = ""


class RunnerConfig(_Section):
    enabled: bool = True  # `flex serve` also runs scripts for this station
    port: int = 29510  # events published on port + 1
    #: seconds a script waits for one station-server call (e.g. a blocking sweep)
    call_timeout: float = 120.0
    #: where a run was submitted from, for which it waits for a person's approval
    #: before it starts. "mcp" is an AI agent (flex-mcp). Empty: nothing waits.
    approval: list[str] = Field(default_factory=lambda: ["mcp"])


class InstrumentConfig(_Section):
    driver: str = ""
    address: str = ""
    simulate: bool = False
    log: list[str] = Field(default_factory=list)  # parameters flex serve logs to the DB
    log_interval: float = 60.0  # seconds between logged reads
    #: station limits on top of the driver's: {"parameter" | "method.argument": [min, max]}
    limits: dict[str, Any] = Field(default_factory=dict)
    #: the safe state: {"parameter": value} or {"method": [arguments]}, applied in order
    safe: dict[str, Any] = Field(default_factory=dict)
    #: a composite's parts: {slot: name of another [instruments.*] entry}
    uses: dict[str, str] = Field(default_factory=dict)

    def build(self, name: str, parts: dict[str, Any] | None = None):
        """Instantiate this entry. ``parts``: the built instruments named in ``uses``.

        With ``simulate = true`` the driver's own stand-in is built
        (:meth:`~flex.instrument.Instrument.simulated`), or a generic one when
        there is no driver, so a whole config can dry-run without hardware.
        """
        if self.simulate:
            if not self.driver:
                from flex.instrument.simulated import SimulatedInstrument

                return SimulatedInstrument(name)
            instrument = components.resolve_driver(self.driver).simulated(name, **self.options())
        else:
            if not self.driver:
                raise ValueError(f"Instrument '{name}' has no driver (and simulate is off)")
            cls = components.resolve_driver(self.driver)
            args = (self.address,) if self.address else ()
            given = parts or {}
            if cls.uses and set(given) != set(cls.uses):  # say so in flex.toml's terms
                missing, extra = set(cls.uses) - set(given), set(given) - set(cls.uses)
                raise ValueError(
                    f"{cls.__name__} needs uses = {{{', '.join(f'{s} = ...' for s in cls.uses)}}}"
                    + (f"; missing {', '.join(sorted(missing))}" if missing else "")
                    + (f"; no part named {', '.join(sorted(extra))}" if extra else ""))
            instrument = cls(name, *args, **self.options(), **given)
            if given and not instrument.components:
                instrument.use(**given)  # a composite that did not register its parts itself
        try:
            instrument.apply_limits(self.limits)
            instrument.apply_safe(self.safe)
        except Exception:
            instrument.close()  # a station rule that does not apply: do not run without it
            raise
        return instrument


class FlexConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    lab: LabInfo = Field(default_factory=LabInfo)
    db: DBConfig = Field(default_factory=DBConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    data: DataConfig = Field(default_factory=DataConfig)
    exp: ExpConfig = Field(default_factory=ExpConfig)
    comms: CommsConfig = Field(default_factory=CommsConfig)
    logs: LogsConfig = Field(default_factory=LogsConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    runner: RunnerConfig = Field(default_factory=RunnerConfig)
    hooks: dict[str, list[str]] = Field(default_factory=dict)
    instruments: dict[str, InstrumentConfig] = Field(default_factory=dict)

    source: Path | None = Field(default=None, exclude=True)

    # -- component builders -------------------------------------------------

    def build_db(self):
        cls = components.resolve("db", self.db.backend)
        return cls(data_root=self.data.root, **self.db.options())

    def build_writer(self, name: str | None = None):
        """The configured writer, or ``name``."""
        cls = components.resolve("writer", name or self.data.writer)
        return cls(**self.data.options())

    def build_storage(self):
        cls = components.resolve("storage", self.storage.backend)
        opts = self.storage.options()
        root = opts.pop("root", self.data.root)  # explicit [storage] root wins
        return cls(root=root, **opts)

    def build_comms(self):
        cls = components.resolve("comms", self.comms.backend)
        return cls(**self.comms.options())

    def build_bus(self) -> EventBus:
        """An EventBus with the configured hooks subscribed."""
        from flex.events import EventBus

        bus = EventBus()
        for event, refs in self.hooks.items():
            key = event.replace("on_", "", 1).replace("_", ".", 1) if event.startswith("on_") else event
            for ref in refs:
                try:
                    bus.subscribe(key, components.load_ref(ref), name=ref)
                except Exception as e:
                    get_logger("config").warning("Hook '%s' not loaded: %s", ref, e)
        return bus


def find_config(path: str | Path | None = None) -> Path | None:
    """Locate the active configuration file, or None if running on pure defaults."""
    if path:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Config file not found: {p}")
        return p
    env = os.environ.get("FLEX_CONFIG")
    if env:
        p = Path(env)
        if not p.exists():
            raise FileNotFoundError(f"$FLEX_CONFIG points to a missing file: {p}")
        return p
    local = Path.cwd() / "flex.toml"
    if local.exists():
        return local
    if USER_CONFIG.exists():
        return USER_CONFIG
    return None


def load_config(path: str | Path | None = None) -> FlexConfig:
    """Load the active configuration (see :func:`find_config`), or pure defaults."""
    found = find_config(path)
    if found is None:
        return FlexConfig()
    with open(found, "rb") as f:
        raw = tomllib.load(f)
    cfg = FlexConfig.model_validate(raw)
    cfg.source = found
    return cfg
