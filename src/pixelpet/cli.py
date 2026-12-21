from __future__ import annotations

import argparse
import asyncio
import time
from dataclasses import replace
from pathlib import Path

from .assistant_state import StatusSnapshot
from .config import (
    ASSISTANT_BACKENDS,
    DISPLAY_MODES,
    LIMITS_BACKENDS,
    THEMES,
    ConfigError,
    RuntimeConfig,
    default_assets_dir,
    default_config_path,
    load_config,
    merge_overrides,
)
from .daemon import PixelPetDaemon, display_for_config, state_reader_for_config
from .display_status import publish
from .led_driver import WIDE_SIZE, DisplayConnectionError, DisplayError, PixelDisplay
from .marquee import RenderedGif, render_status_gif
from .pet_pack import PetPackError, create_pet_pack, list_pets, load_pet
from .playback import gif_frame_sequence
from .status import REQUIRED_STATUSES, Status
from .wide_display import render_wide_pet

MAX_RECONNECT_SECONDS = 30


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except PetPackError as exc:
        parser.exit(2, f"pixelpet: {exc}\n")
    except DisplayError as exc:
        parser.exit(2, f"pixelpet: {exc}\n")
    except ConfigError as exc:
        parser.exit(2, f"pixelpet: {exc}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pixelpet")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="Run the status daemon.")
    add_common_config_flags(run)
    run.add_argument("--address", help="Bluetooth address of the iPixel display.")
    run.add_argument("--device", help="Configured display name from [display.devices].")
    run.add_argument("--theme", choices=THEMES, help="Override the rate-limit theme.")
    run.add_argument("--brightness", type=int, help="Fixed display brightness.")
    run.add_argument("--save-slot", type=int, help="Save GIFs to this display slot before showing them.")
    run.add_argument("--playback", choices=["gif", "stream"], help="Display playback mode.")
    run.add_argument("--mode", dest="display_mode", choices=DISPLAY_MODES, help="Display content mode.")
    run.add_argument("--stream-frame-ms", type=int, help="Frame cadence for stream playback.")
    run.add_argument("--pet", dest="pet_id", help="Pet id to use.")
    run.add_argument("--assets-dir", type=Path, help="Directory containing pet packs.")
    run.add_argument("--assistant-backend", action="append", choices=ASSISTANT_BACKENDS, help="Assistant backend(s) to watch; repeat for multiple.")
    run.add_argument("--limits-backend", choices=LIMITS_BACKENDS, help="Assistant shown in rate-limit mode.")
    run.add_argument("--codex-home", type=Path, help="Codex home directory.")
    run.add_argument("--claude-home", type=Path, help="Claude Code config directory.")
    run.add_argument("--hermes-home", type=Path, help="Hermes Agent home directory.")
    run.add_argument("--opencode-db-path", type=Path, help="OpenCode SQLite database path.")
    run.add_argument("--vscode-user-dir", type=Path, help="VS Code user data directory.")
    run.add_argument("--poll-seconds", type=float, help="Polling interval.")
    run.add_argument("--done-timeout-seconds", type=float, help="How long done stays visible.")
    run.add_argument("--no-hot-reload", action="store_true", help="Disable config hot reload while running.")
    run.add_argument("--no-replay-gifs", action="store_true", help="Disable re-sending unchanged GIFs after they finish.")
    run.add_argument("--dry-run", action="store_true", help="Print status changes without display hardware.")
    run.add_argument("--once", action="store_true", help="Send one status GIF and exit.")
    run.set_defaults(func=run_daemon)

    status = subparsers.add_parser("status", help="Print the current inferred assistant status once.")
    add_common_config_flags(status)
    status.add_argument("--assistant-backend", action="append", choices=ASSISTANT_BACKENDS, help="Assistant backend(s) to watch; repeat for multiple.")
    status.add_argument("--limits-backend", choices=LIMITS_BACKENDS, help="Assistant shown in rate-limit mode.")
    status.add_argument("--codex-home", type=Path, help="Codex home directory.")
    status.add_argument("--claude-home", type=Path, help="Claude Code config directory.")
    status.add_argument("--hermes-home", type=Path, help="Hermes Agent home directory.")
    status.add_argument("--opencode-db-path", type=Path, help="OpenCode SQLite database path.")
    status.add_argument("--vscode-user-dir", type=Path, help="VS Code user data directory.")
    status.add_argument("--done-timeout-seconds", type=float, help="How long done stays visible.")
    status.add_argument("--mode", dest="display_mode", choices=DISPLAY_MODES, help="Print assistant status, rate limits or stocks.")
    status.set_defaults(func=print_status, display_mode="pet")

    show = subparsers.add_parser("show", help="Send one explicit status GIF and exit.")
    add_common_config_flags(show)
    show.add_argument("status", choices=[status.value for status in REQUIRED_STATUSES])
    show.add_argument("--address", help="Bluetooth address of the iPixel display.")
    show.add_argument("--device", help="Configured display name from [display.devices].")
    show.add_argument("--brightness", type=int, help="Fixed display brightness.")
    show.add_argument("--save-slot", type=int, help="Save GIFs to this display slot before showing them.")
    show.add_argument("--playback", choices=["gif", "stream"], help="Display playback mode.")
    show.add_argument("--stream-frame-ms", type=int, help="Frame cadence for stream playback.")
    show.add_argument("--pet", dest="pet_id", help="Pet id to use.")
    show.add_argument("--assets-dir", type=Path, help="Directory containing pet packs.")
    show.add_argument("--message", help="Marquee message to render.")
    show.add_argument("--dry-run", action="store_true", help="Print the GIF path without display hardware.")
    show.set_defaults(func=show_explicit_status)

    scan = subparsers.add_parser("scan", help="Scan for nearby BLE devices.")
    scan.add_argument("--timeout", type=float, default=5.0)
    scan.set_defaults(func=scan_devices)

    pets = subparsers.add_parser("pets", help="Manage LED pet packs.")
    pets_sub = pets.add_subparsers(dest="pets_command", required=True)

    pets_list = pets_sub.add_parser("list", help="List available pets.")
    pets_list.add_argument("--assets-dir", type=Path, default=default_assets_dir())
    pets_list.set_defaults(func=list_pet_packs)

    pets_validate = pets_sub.add_parser("validate", help="Validate a pet pack.")
    pets_validate.add_argument("pet_id")
    pets_validate.add_argument("--assets-dir", type=Path, default=default_assets_dir())
    pets_validate.add_argument("--skip-image-checks", action="store_true")
    pets_validate.set_defaults(func=validate_pet_pack)

    pets_create = pets_sub.add_parser("create", help="Create a new pet-pack skeleton.")
    pets_create.add_argument("pet_id")
    pets_create.add_argument("--display-name")
    pets_create.add_argument("--assets-dir", type=Path, default=default_assets_dir())
    pets_create.add_argument("--overwrite", action="store_true")
    pets_create.set_defaults(func=create_pet)

    return parser


def add_common_config_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, help="Config TOML path.")


def run_daemon(args: argparse.Namespace) -> int:
    config = _config_from_args(args)
    pet = load_pet(config.pet_id, config.assets_dir)
    pet.validate_or_raise(check_images=True)
    daemon = PixelPetDaemon.from_config(config, pet)

    async def _run() -> None:
        preferred = await connect_preferred_display(config)
        if preferred is not None:
            daemon.display = preferred
            daemon.config = replace(config, address=preferred.address)
        if args.once:
            await daemon.run_once()
        else:
            await run_with_hot_reload(args, daemon)

    asyncio.run(_run())
    return 0


async def run_with_hot_reload(args: argparse.Namespace, daemon: PixelPetDaemon) -> None:
    config_path = args.config or default_config_path()
    config_stamp = file_stamp(config_path)
    last_minute = int(time.time() // 60)
    reported = None
    failures = 0

    try:
        while True:
            try:
                await daemon.display.connect()
                await daemon.tick()
            except DisplayConnectionError as exc:
                if not failures:
                    print(f"{exc}; reconnecting when the display is available", flush=True)
                await daemon.drop_connection()
                delay = min(MAX_RECONNECT_SECONDS, 2 ** min(failures, 10))
                failures += 1
            else:
                if failures:
                    print("Display reconnected.", flush=True)
                failures = 0
                delay = daemon.sleep_seconds()
            if not failures and daemon.config != reported and not daemon.config.dry_run:
                try:
                    publish(config_path, daemon.config)
                except (OSError, ValueError) as exc:
                    print(f"Could not save display status: {exc}", flush=True)
                reported = daemon.config
            await asyncio.sleep(delay)
            minute = int(time.time() // 60)
            check_schedule = daemon.config.automatic and minute != last_minute
            last_minute = minute
            if daemon.config.hot_reload:
                config_stamp = await reload_config_if_changed(
                    args, daemon, config_path, config_stamp, check_schedule=check_schedule, connected=not failures
                )
    finally:
        await daemon.display.disconnect()


async def reload_config_if_changed(
    args: argparse.Namespace,
    daemon: PixelPetDaemon,
    config_path: Path,
    last_stamp: tuple[int, int] | None,
    *,
    check_schedule: bool = False,
    connected: bool = True,
) -> tuple[int, int] | None:
    current_stamp = file_stamp(config_path)
    if current_stamp == last_stamp and not check_schedule:
        return last_stamp

    try:
        config = _config_from_args(args)
        if config.preferred_address and not config.dry_run:
            address = config.preferred_address
            if daemon.config.address == address or await display_is_nearby(address):
                config = replace(config, address=address)
        if config == daemon.config and current_stamp == last_stamp:
            return current_stamp
        pet = load_pet(config.pet_id, config.assets_dir)
        pet.validate_or_raise(check_images=True)
        await daemon.reconfigure(config, pet, connect=connected)
    except Exception as exc:
        print(f"config reload failed: {exc}", flush=True)
    else:
        print(f"config reloaded: {config_path}", flush=True)
    return current_stamp


def file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.expanduser().stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def print_status(args: argparse.Namespace) -> int:
    config = _config_from_args(args)
    reader = state_reader_for_config(config)
    snapshot = reader.current_status()
    if snapshot.rate_limits is not None:
        print(snapshot.rate_limits.summary())
    elif snapshot.stock is not None:
        print(snapshot.reason)
    else:
        print(f"{snapshot.status.value}: {snapshot.reason}")
    return 0


def scan_devices(args: argparse.Namespace) -> int:
    async def _scan() -> None:
        try:
            from bleak import BleakScanner
        except ImportError as exc:
            raise RuntimeError("Install pypixelcolor or bleak before scanning.") from exc
        devices = await BleakScanner.discover(timeout=args.timeout)
        for device in devices:
            name = device.name or "(unnamed)"
            print(f"{device.address}\t{name}")

    asyncio.run(_scan())
    return 0


async def display_is_nearby(address: str) -> bool:
    from bleak import BleakScanner
    from bleak.exc import BleakError

    try:
        return await BleakScanner.find_device_by_address(address, timeout=4.0) is not None
    except (BleakError, OSError, TimeoutError) as exc:
        print(f"Could not scan for the preferred display: {exc}", flush=True)
        return False


async def connect_preferred_display(config: RuntimeConfig) -> PixelDisplay | None:
    address = config.preferred_address
    if config.dry_run or address is None or address == config.address or not await display_is_nearby(address):
        return None

    display = PixelDisplay(address, brightness=config.brightness, save_slot=config.save_slot)
    try:
        await display.connect()
    except DisplayError as exc:
        print(f"{exc} Trying the fallback display.", flush=True)
        return None
    width, height = display.size
    print(f"Selected nearby display {address} ({width}x{height})", flush=True)
    return display


def show_explicit_status(args: argparse.Namespace) -> int:
    config = _config_from_args(args)
    pet = load_pet(config.pet_id, config.assets_dir)
    pet.validate_or_raise(check_images=True)
    status = Status(args.status)
    source = pet.gif_for(status)

    async def _show() -> RenderedGif:
        if not config.dry_run and not config.address:
            raise DisplayError("Display address is required unless --dry-run is set.")
        display = await connect_preferred_display(config) or display_for_config(config)
        await display.connect()
        try:
            if display.size == WIDE_SIZE:
                rendered = render_wide_pet(
                    source, StatusSnapshot(status, "Explicit status"), args.message, config.marquee
                )
            else:
                rendered = render_status_gif(source, pet.pet_id, status, args.message, config.marquee)
            if config.playback == "stream":
                frames = gif_frame_sequence(rendered.path, rendered.key, config.marquee.cache_dir)
                for frame in frames.frames:
                    await display.show_image(frame)
                    await asyncio.sleep(max(0.05, config.stream_frame_ms / 1000))
            else:
                await display.show_gif(rendered.path)
            return rendered
        finally:
            await display.disconnect()

    rendered = asyncio.run(_show())
    print(f"status={status.value} gif={rendered.path}")
    return 0


def list_pet_packs(args: argparse.Namespace) -> int:
    pets = list_pets(args.assets_dir)
    if not pets:
        print("No pet packs found.")
        return 0
    for pet in pets:
        print(f"{pet.pet_id}\t{pet.display_name}\t{pet.root}")
    return 0


def validate_pet_pack(args: argparse.Namespace) -> int:
    pet = load_pet(args.pet_id, args.assets_dir)
    errors = pet.validate(check_images=not args.skip_image_checks)
    if errors:
        for error in errors:
            print(f"error: {error}")
        return 1
    print(f"{pet.pet_id} is valid.")
    return 0


def create_pet(args: argparse.Namespace) -> int:
    root = create_pet_pack(
        args.pet_id,
        display_name=args.display_name,
        assets_dir=args.assets_dir,
        overwrite=args.overwrite,
    )
    print(root)
    return 0


def _config_from_args(args: argparse.Namespace) -> RuntimeConfig:
    config = load_config(args.config, display_device=getattr(args, "device", None))
    overrides = {
        "address": getattr(args, "address", None),
        "brightness": getattr(args, "brightness", None),
        "save_slot": getattr(args, "save_slot", None),
        "playback": getattr(args, "playback", None),
        "display_mode": getattr(args, "display_mode", None),
        "theme": getattr(args, "theme", None),
        "stream_frame_ms": getattr(args, "stream_frame_ms", None),
        "pet_id": getattr(args, "pet_id", None),
        "assets_dir": getattr(args, "assets_dir", None),
        "assistant_backends": _assistant_backends_override(args),
        "limits_backend": getattr(args, "limits_backend", None),
        "codex_home": getattr(args, "codex_home", None),
        "claude_home": getattr(args, "claude_home", None),
        "hermes_home": getattr(args, "hermes_home", None),
        "opencode_db_path": getattr(args, "opencode_db_path", None),
        "vscode_user_dir": getattr(args, "vscode_user_dir", None),
        "poll_seconds": getattr(args, "poll_seconds", None),
        "done_timeout_seconds": getattr(args, "done_timeout_seconds", None),
        "hot_reload": False if getattr(args, "no_hot_reload", False) else None,
        "replay_gifs": False if getattr(args, "no_replay_gifs", False) else None,
        "dry_run": True if getattr(args, "dry_run", False) else None,
    }
    if overrides["address"] is not None:
        config = replace(config, preferred_address=None)
    return merge_overrides(config, **overrides)


def _assistant_backends_override(args: argparse.Namespace) -> tuple[str, ...] | None:
    selected = getattr(args, "assistant_backend", None)
    if not selected:
        return None
    return tuple(dict.fromkeys(selected))


if __name__ == "__main__":
    raise SystemExit(main())
