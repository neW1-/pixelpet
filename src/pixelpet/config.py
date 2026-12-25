from __future__ import annotations

import os
import platform
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


ASSISTANT_BACKENDS: tuple[str, ...] = ("codex_desktop", "opencode_cli", "vscode_copilot", "claude_code", "hermes_agent")
LIMITS_BACKENDS: tuple[str, ...] = ("codex_desktop", "opencode_cli", "claude_code", "hermes_agent", "auto")
DISPLAY_MODES = ("pet", "rate_limits", "stocks")
MAX_STOCKS = 20
HERMES_THEMES = ("hermes", "hermes-orchestrator", "hermes-engineer", "hermes-researcher", "hermes-analyst", "hermes-reviewer", "hermes-writer", "hermes-bills")
LIVE_THEMES = ("hal", "radar", "bot", "peaks", "lighthouse", "jelly", "rocket", "cat", "terminal", "reactor", "signal")
QUOTA_THEMES = ("classic", "dusk", "minimal", "bars", "jumbo", "ember", "battery", "orbit", *LIVE_THEMES)
THEMES = (*QUOTA_THEMES, *HERMES_THEMES, "now_playing")


class ConfigError(ValueError):
    pass


def default_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()


def default_hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()


def default_claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")).expanduser()


def default_opencode_db_path() -> Path:
    configured = os.environ.get("OPENCODE_DB_PATH")
    if configured:
        return Path(configured).expanduser()
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return (data_home / "opencode" / "opencode.db").expanduser()


def default_vscode_user_dir() -> Path | None:
    configured = os.environ.get("VSCODE_USER_DIR")
    if configured:
        return Path(configured).expanduser()
    home = Path.home()
    system = platform.system()
    if system == "Darwin":
        candidates = (
            home / "Library" / "Application Support" / "Code",
            home / "Library" / "Application Support" / "Code - Insiders",
            home / "Library" / "Application Support" / "VSCodium",
        )
    elif system == "Windows":
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        candidates = (base / "Code", base / "Code - Insiders", base / "VSCodium")
    else:
        candidates = (
            home / ".config" / "Code",
            home / ".config" / "Code - Insiders",
            home / ".config" / "VSCodium",
        )
    for candidate in candidates:
        if (candidate / "User").exists():
            return candidate
    return candidates[0]


def project_root() -> Path:
    starts = [Path.cwd(), Path(__file__).resolve()]
    for start in starts:
        directory = start if start.is_dir() else start.parent
        for candidate in (directory, *directory.parents):
            if (candidate / "pyproject.toml").exists():
                return candidate
    return Path(__file__).resolve().parents[2]


def default_config_path() -> Path:
    return project_root() / "config.toml"


def default_assets_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "assets" / "pets"


def default_render_cache_dir() -> Path:
    return project_root() / ".pixelpet" / "render-cache"


DEFAULT_MARQUEE_SOURCES: tuple[str, ...] = ("status", "activity", "thread_title")


@dataclass(frozen=True)
class MarqueeConfig:
    enabled: bool = True
    badge_patterns: bool = True
    show_cost: bool = True
    source: str = "thread_title"
    sources: tuple[str, ...] = DEFAULT_MARQUEE_SOURCES
    separator: str = " / "
    per_source_max_chars: int | None = 16
    font: str = "3x5"
    max_chars: int = 24
    frame_ms: int = 120
    scroll_step_px: int = 2
    max_frames: int = 72
    cache_dir: Path = field(default_factory=default_render_cache_dir)


@dataclass(frozen=True)
class RuntimeConfig:
    address: str | None = None
    brightness: int | None = 20
    save_slot: int | None = None
    playback: str = "gif"
    stream_frame_ms: int = 220
    pet_id: str = "dino"
    assets_dir: Path = default_assets_dir()
    assistant_backends: tuple[str, ...] = ("codex_desktop",)
    limits_backend: str = "codex_desktop"
    codex_home: Path = default_codex_home()
    claude_home: Path = default_claude_home()
    hermes_home: Path = default_hermes_home()
    opencode_db_path: Path = default_opencode_db_path()
    vscode_user_dir: Path | None = None
    poll_seconds: float = 3.0
    done_timeout_seconds: float = 300.0
    active_window_seconds: float = 300.0
    hot_reload: bool = True
    replay_gifs: bool = True
    dry_run: bool = False
    marquee: MarqueeConfig = field(default_factory=MarqueeConfig)
    display_mode: str = "pet"
    stock_symbols: tuple[str, ...] = ()
    stock_seconds: float = 5.0
    stock_refresh_seconds: float = 30.0
    stock_slide: bool = False
    stock_slide_step: int = 2
    theme: str = "classic"
    automatic: bool = False
    preferred_address: str | None = None


def load_config(path: Path | None = None, *, display_device: str | None = None) -> RuntimeConfig:
    config_path = path or default_config_path()
    if not config_path.exists():
        if display_device is not None:
            raise ConfigError(f"Display device {display_device!r} is not configured")
        return RuntimeConfig()

    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {config_path}: {exc}") from exc
    display = _table(data.get("display"))
    automatic = _optional_bool(display.get("automatic"), False)
    if automatic:
        display = scheduled_display(display, _table(data.get("schedule")), datetime.now())
    pet = _table(data.get("pet"))
    daemon = _table(data.get("daemon"))
    assistant = _table(data.get("assistant"))
    limits = _table(data.get("limits"))
    codex = _table(data.get("codex"))
    claude = _table(data.get("claude"))
    hermes = _table(data.get("hermes"))
    opencode = _table(data.get("opencode"))
    vscode = _table(data.get("vscode"))
    marquee = _table(data.get("marquee"))
    stocks = _table(data.get("stocks"))

    address, preferred_address = _display_addresses(display, display_device)
    return RuntimeConfig(
        address=address,
        preferred_address=preferred_address,
        brightness=_optional_int(display.get("brightness"), default=20),
        save_slot=_optional_int(display.get("save_slot"), default=None),
        playback=_playback_mode(display.get("playback")),
        display_mode=_display_mode(display.get("mode")),
        stock_symbols=_stock_symbols(stocks.get("symbols")),
        stock_seconds=max(1.0, _optional_float(stocks.get("seconds_per_stock"), default=5.0)),
        stock_refresh_seconds=max(10.0, _optional_float(stocks.get("refresh_seconds"), default=30.0)),
        stock_slide=_optional_bool(stocks.get("slide"), default=False),
        stock_slide_step=min(16, max(1, _optional_int(stocks.get("slide_step_px"), default=2) or 2)),
        theme=_theme(display.get("theme")),
        automatic=automatic,
        stream_frame_ms=_optional_int(display.get("stream_frame_ms"), default=220) or 220,
        pet_id=_optional_str(pet.get("id")) or "dino",
        assets_dir=_path(pet.get("assets_dir"), default_assets_dir()),
assistant_backends=_assistant_backends(assistant.get("backend")),
        limits_backend=_limits_backend(limits.get("backend")),
        codex_home=_path(codex.get("home"), default_codex_home()),
        claude_home=_path(claude.get("home"), default_claude_home()),
        hermes_home=_path(hermes.get("home"), default_hermes_home()),
        opencode_db_path=_path(opencode.get("db_path"), default_opencode_db_path()),
        vscode_user_dir=_optional_path(vscode.get("user_dir")),
        poll_seconds=_optional_float(daemon.get("poll_seconds"), default=3.0),
        done_timeout_seconds=_optional_float(daemon.get("done_timeout_seconds"), default=300.0),
        active_window_seconds=_optional_float(daemon.get("active_window_seconds"), default=300.0),
        hot_reload=_optional_bool(daemon.get("hot_reload"), default=True),
        replay_gifs=_optional_bool(daemon.get("replay_gifs"), default=True),
        dry_run=bool(daemon.get("dry_run", False)),
        marquee=MarqueeConfig(
            enabled=_optional_bool(marquee.get("enabled"), default=True),
            badge_patterns=_optional_bool(marquee.get("badge_patterns"), default=True),
            show_cost=_optional_bool(marquee.get("show_cost"), default=True),
            source=_optional_str(marquee.get("source")) or "thread_title",
            sources=_optional_str_tuple(marquee.get("sources"), DEFAULT_MARQUEE_SOURCES),
            separator=_optional_raw_str(marquee.get("separator")) or " / ",
            per_source_max_chars=_optional_int(marquee.get("per_source_max_chars"), default=16),
            font=_optional_str(marquee.get("font")) or "3x5",
            max_chars=_optional_int(marquee.get("max_chars"), default=24) or 24,
            frame_ms=_optional_int(marquee.get("frame_ms"), default=120) or 120,
            scroll_step_px=_optional_int(marquee.get("scroll_step_px"), default=2) or 2,
            max_frames=_optional_int(marquee.get("max_frames"), default=72) or 72,
            cache_dir=_path(marquee.get("cache_dir"), default_render_cache_dir()),
        ),
    )


def merge_overrides(config: RuntimeConfig, **overrides: Any) -> RuntimeConfig:
    values = {
        "address": config.address,
        "preferred_address": config.preferred_address,
        "brightness": config.brightness,
        "save_slot": config.save_slot,
        "playback": config.playback,
        "display_mode": config.display_mode,
        "stock_symbols": config.stock_symbols,
        "stock_seconds": config.stock_seconds,
        "stock_refresh_seconds": config.stock_refresh_seconds,
        "stock_slide": config.stock_slide,
        "stock_slide_step": config.stock_slide_step,
        "theme": config.theme,
        "automatic": config.automatic,
        "stream_frame_ms": config.stream_frame_ms,
        "pet_id": config.pet_id,
        "assets_dir": config.assets_dir,
        "assistant_backends": config.assistant_backends,
        "limits_backend": config.limits_backend,
        "codex_home": config.codex_home,
        "claude_home": config.claude_home,
        "hermes_home": config.hermes_home,
        "opencode_db_path": config.opencode_db_path,
        "vscode_user_dir": config.vscode_user_dir,
        "poll_seconds": config.poll_seconds,
        "done_timeout_seconds": config.done_timeout_seconds,
        "active_window_seconds": config.active_window_seconds,
        "hot_reload": config.hot_reload,
        "replay_gifs": config.replay_gifs,
        "dry_run": config.dry_run,
        "marquee": config.marquee,
    }
    for key, value in overrides.items():
        if value is not None:
            if key == "assistant_backends" and isinstance(value, list):
                value = tuple(value)
            values[key] = value
    return RuntimeConfig(**values)


def _table(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _optional_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _optional_raw_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _optional_str_tuple(value: object, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return default
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",")]
    elif isinstance(value, list | tuple):
        items = [item.strip() for item in value if isinstance(item, str)]
    else:
        return default
    return tuple(item for item in items if item) or default


def _optional_int(value: object, default: int | None = None) -> int | None:
    if value is None:
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        return int(value)
    return default


def _optional_float(value: object, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and value.strip():
        return float(value)
    return default


def _optional_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _playback_mode(value: object) -> str:
    mode = (_optional_str(value) or "gif").lower()
    if mode not in {"gif", "stream"}:
        return "gif"
    return mode


def _theme(value: object) -> str:
    theme = (_optional_str(value) or "classic").lower()
    if theme not in THEMES:
        raise ConfigError(f"Unknown theme {theme!r}; expected one of {', '.join(THEMES)}")
    return theme


def scheduled_display(display: dict[str, object], schedule: dict[str, object], now: datetime) -> dict[str, object]:
    profiles = {}
    for period in ("day", "night"):
        profile = _table(schedule.get(period))
        start = _optional_str(profile.get("start"))
        if not start or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", start):
            raise ConfigError(f"Expected HH:MM for schedule.{period}.start")
        if start in profiles:
            raise ConfigError("Day and night must start at different times")
        selected = display.copy()
        for key in ("device", "brightness", "theme"):
            if key in profile:
                selected[key] = profile[key]
        _display_addresses(selected)
        _theme(selected.get("theme"))
        profiles[start] = selected

    # Before the first transition of the day, yesterday's last profile is active.
    clock = now.strftime("%H:%M")
    active = max((start for start in profiles if start <= clock), default=max(profiles))
    return profiles[active]


def _display_mode(value: object) -> str:
    mode = (_optional_str(value) or "pet").lower()
    if mode not in DISPLAY_MODES:
        raise ConfigError(f"Unknown display mode {mode!r}; expected one of: {', '.join(DISPLAY_MODES)}")
    return mode


def _stock_symbols(value: object) -> tuple[str, ...]:
    symbols = tuple(dict.fromkeys(symbol.upper() for symbol in _optional_str_tuple(value, ())))
    for symbol in symbols:
        if not re.fullmatch(r"[A-Z0-9.^=-]{1,20}", symbol):
            raise ConfigError(f"Invalid stock symbol {symbol!r}")
    if len(symbols) > MAX_STOCKS:
        raise ConfigError(f"Choose at most {MAX_STOCKS} stock symbols")
    return symbols


def _display_addresses(
    display: dict[str, object], device_override: str | None = None
) -> tuple[str | None, str | None]:
    device = device_override or _optional_str(display.get("device"))
    if device is None:
        return _optional_str(display.get("address")), None
    if device == "auto":
        preferred = _optional_str(display.get("preferred_device"))
        fallback = _optional_str(display.get("fallback_device"))
        if preferred is None or fallback is None:
            raise ConfigError("Automatic display selection requires preferred_device and fallback_device in [display]")
        return _named_display_address(display, fallback), _named_display_address(display, preferred)
    return _named_display_address(display, device), None


def _named_display_address(display: dict[str, object], device: str) -> str:
    address = _optional_str(_table(display.get("devices")).get(device))
    if address is None:
        raise ConfigError(f"Display device {device!r} is not configured in [display.devices]")
    return address


def _assistant_backends(value: object) -> tuple[str, ...]:
    if value is None:
        return ("codex_desktop",)
    if isinstance(value, str):
        items = [item.strip() for item in value.split(",")]
    elif isinstance(value, list | tuple):
        items = [item for item in value if isinstance(item, str)]
    else:
        return ("codex_desktop",)
    backends: list[str] = []
    for item in items:
        if not item.strip():
            continue
        backend = _assistant_backend(item)
        if backend not in backends:
            backends.append(backend)
    return tuple(backends) or ("codex_desktop",)


def _assistant_backend(value: object) -> str:
    backend = (_optional_str(value) or "codex_desktop").lower()
    aliases = {
        "codex": "codex_desktop",
        "codex-desktop": "codex_desktop",
        "opencode": "opencode_cli",
        "opencode-cli": "opencode_cli",
        "opencode-go": "opencode_cli",
        "opencode_go": "opencode_cli",
        "vscode": "vscode_copilot",
        "vscode-copilot": "vscode_copilot",
        "vscode_copilot": "vscode_copilot",
        "copilot": "vscode_copilot",
        "claude": "claude_code",
        "claude-code": "claude_code",
        "hermes": "hermes_agent",
        "hermes-agent": "hermes_agent",
    }
    backend = aliases.get(backend, backend)
    if backend not in ASSISTANT_BACKENDS:
        allowed = ", ".join(ASSISTANT_BACKENDS)
        raise ConfigError(f"Unknown assistant backend {backend!r}; expected one of: {allowed}")
    return backend


def _limits_backend(value: object) -> str:
    if isinstance(value, str) and value.strip().lower() == "auto":
        return "auto"
    backend = _assistant_backend(value)
    if backend not in LIMITS_BACKENDS:
        raise ConfigError(f"No rate limits for {backend!r}; expected one of: {', '.join(LIMITS_BACKENDS)}")
    return backend


def _path(value: object, default: Path) -> Path:
    text = _optional_str(value)
    return Path(text).expanduser() if text else default


def _optional_path(value: object) -> Path | None:
    text = _optional_str(value)
    return Path(text).expanduser() if text else None
