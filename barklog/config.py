"""Configuration: defaults, overridden by an optional TOML file."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(Exception):
    pass


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "barklog"


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "barklog" / "config.toml"


@dataclass
class Audio:
    # Name (or part of it) or index from `barklog devices`. Empty = system default.
    device: str | int = ""


@dataclass
class Detection:
    # Low, because two windows in a row are needed. docs/tuning.md has the numbers for both.
    threshold: float = 0.1  # a bark starts at or above this score
    release: float = 0.1  # and lasts until the score drops below this one
    min_windows: int = 2  # consecutive windows needed to start (0.5 s apart)
    merge_gap: float = 10.0  # barks closer together than this are one bout, seconds
    only_own_dog: bool = False  # needs `barklog learn-dog` first, see docs/own-dog.md


@dataclass
class Sounds:
    """Other sounds to log. docs/tuning.md says how reliable each one is."""

    howling: bool = False
    doorbell: bool = False
    breaking_glass: bool = False

    @property
    def chosen(self) -> list[str]:
        return [f.name for f in fields(self) if getattr(self, f.name)]


@dataclass
class Storage:
    database: str = ""  # empty = <data dir>/barklog.db
    save_clips: bool = False
    clips_dir: str = ""  # empty = <data dir>/clips


@dataclass
class Notify:
    ntfy_url: str = ""  # e.g. https://ntfy.sh/some-long-random-topic
    webhook_url: str = ""
    min_interval: float = 900.0  # seconds between pushes
    digest_at: str = ""  # local time like 08:00, empty = no daily digest


@dataclass
class Mqtt:
    host: str = ""  # empty = off
    port: int = 1883
    username: str = ""
    password: str = ""
    topic: str = "barklog"
    ha_discovery: bool = True


@dataclass
class Config:
    audio: Audio = field(default_factory=Audio)
    detection: Detection = field(default_factory=Detection)
    sounds: Sounds = field(default_factory=Sounds)
    storage: Storage = field(default_factory=Storage)
    notify: Notify = field(default_factory=Notify)
    mqtt: Mqtt = field(default_factory=Mqtt)

    @property
    def database(self) -> Path:
        custom = self.storage.database
        return Path(custom).expanduser() if custom else data_dir() / "barklog.db"

    @property
    def clips_dir(self) -> Path:
        custom = self.storage.clips_dir
        return Path(custom).expanduser() if custom else data_dir() / "clips"

    def validate(self) -> None:
        d = self.detection
        if not 0 < d.release <= d.threshold <= 1:
            raise ConfigError("detection needs 0 < release <= threshold <= 1")
        if d.min_windows < 1:
            raise ConfigError("detection.min_windows must be at least 1")
        if d.merge_gap < 1:
            raise ConfigError("detection.merge_gap must be at least 1 second")
        if self.notify.min_interval < 0:
            raise ConfigError("notify.min_interval must not be negative")
        if self.notify.digest_at:
            try:
                # Not fromisoformat alone: it would also take 08 or 08:00:30.
                at = datetime.strptime(self.notify.digest_at, "%H:%M")
            except ValueError:
                raise ConfigError("notify.digest_at must be a time like 08:00") from None
            self.notify.digest_at = f"{at:%H:%M}"  # 8:00 is fine too
            if not (self.notify.ntfy_url or self.notify.webhook_url):
                raise ConfigError("notify.digest_at needs notify.ntfy_url or notify.webhook_url")
        for key in ("ntfy_url", "webhook_url"):
            # The URL may be secret, so the messages never repeat it.
            url = getattr(self.notify, key)
            if not url:
                continue
            if not url.isascii() or not url.isprintable() or " " in url:
                raise ConfigError(f"notify.{key} has a space or special character in it")
            try:
                parts = urlsplit(url)
                valid = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
            except ValueError:
                valid = False
            if not valid:
                raise ConfigError(f"notify.{key} must look like https://host/path")
            if parts.username is not None:
                raise ConfigError(f"notify.{key}: user:password@ in the address is not supported")


def _coerce(name: str, value, default):
    """Check a TOML value against the type of its default."""
    if name == "audio.device":
        ok = isinstance(value, (str, int)) and not isinstance(value, bool)
    elif isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, float):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        value = float(value) if ok else value
    else:
        ok = type(value) is type(default)
    if not ok:
        # Not repeated in the message: it could be a password.
        raise ConfigError(f"{name}: expected a {type(default).__name__}")
    return value


def load(path: Path | None = None) -> Config:
    """Load the given file, or the default one if it exists."""
    config = Config()
    if path is None:
        path = default_config_path()
        if not path.exists():
            return config
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e.strerror}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e

    sections = {f.name for f in fields(Config)}
    for section, values in raw.items():
        if section not in sections or not isinstance(values, dict):
            raise ConfigError(f"{path}: unknown section or misplaced key '{section}'")
        target = getattr(config, section)
        known = {f.name for f in fields(target)}
        for key, value in values.items():
            if key not in known:
                raise ConfigError(f"{path}: unknown setting '{section}.{key}'")
            setattr(target, key, _coerce(f"{section}.{key}", value, getattr(target, key)))
    config.validate()
    return config
