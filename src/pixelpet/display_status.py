import argparse
import os
import tomllib
from pathlib import Path

from .config import RuntimeConfig


def publish(path: Path, config: RuntimeConfig) -> None:
    pid = os.getpid()
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    devices = data.get("display", {}).get("devices", {})
    device = next((key for key, address in devices.items() if address == config.address), None)
    label = f"LED {device}" if device else config.address
    brightness = f"{config.brightness}%" if config.brightness is not None else "Device default"
    mode = "Auto" if config.automatic or config.preferred_address else "Manual"
    theme = {"rate_limits": config.theme, "stocks": "stocks"}.get(config.display_mode, config.pet_id)
    status = path.parent / ".pixelpet" / "display.status"
    status.parent.mkdir(exist_ok=True)
    temporary = status.with_suffix(f".{pid}.tmp")
    temporary.write_text(f"{pid}\nActive     {label}\nTheme      {theme}\nBrightness {brightness}\nMode       {mode}\n")
    temporary.replace(status)


def main() -> None:
    parser = argparse.ArgumentParser(description="Show the last published display settings.")
    parser.add_argument("--config", type=Path, help="Configuration used by the running daemon.")
    args = parser.parse_args()
    root = args.config.resolve().parent if args.config else Path(__file__).resolve().parents[2]
    directory = root / ".pixelpet"
    try:
        pid, details = (directory / "display.status").read_text().split("\n", 1)
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        print("PixelPet stopped or waiting for the first display update.")
        return
    print(details, end="")


if __name__ == "__main__":
    main()
