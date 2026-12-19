from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from pixelpet.cli import build_parser, main
from pixelpet.cli import _config_from_args as config_from_args


class CliConfigTest(unittest.TestCase):
    AUTO_DISPLAY = """
[display]
device = "auto"
preferred_device = "wide"
fallback_device = "2"
mode = "pet"
[display.devices]
wide = "WIDE"
"2" = "USUAL"
"""

    def test_run_auto_selects_display_and_renders_its_native_size(self) -> None:
        cases = (
            (True, False, ["WIDE"], (64, 16)),
            (False, False, ["USUAL"], (32, 32)),
            (True, True, ["WIDE", "USUAL"], (32, 32)),
        )
        for nearby, fail_connect, addresses, size in cases:
            with self.subTest(nearby=nearby, fail_connect=fail_connect), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = root / "config.toml"
                config.write_text(self.AUTO_DISPLAY + f'[marquee]\ncache_dir = "{root / "cache"}"\n')
                wide = self._bluetooth_client(64, 16)
                usual = self._bluetooth_client(32, 32)
                if fail_connect:
                    wide.connect.side_effect = OSError("panel went offline")
                clients = {"WIDE": wide, "USUAL": usual}
                with (
                    patch("bleak.BleakScanner.find_device_by_address", return_value=object() if nearby else None),
                    patch("pypixelcolor.AsyncClient", side_effect=clients.__getitem__) as connect,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(main(["run", "--config", str(config), "--once", "--playback", "stream"]), 0)

                self.assertEqual([call.args[0] for call in connect.call_args_list], addresses)
                sent = clients[addresses[-1]].send_image
                sent.assert_awaited_once()
                with Image.open(sent.await_args.args[0]) as frame:
                    self.assertEqual(frame.size, size)

    def test_explicit_target_overrides_auto_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(self.AUTO_DISPLAY)
            for flag, value, address in (("--address", "DIRECT", "DIRECT"), ("--device", "2", "USUAL")):
                args = build_parser().parse_args(["run", "--config", str(path), flag, value])
                config = config_from_args(args)
                self.assertEqual(config.address, address)
                self.assertIsNone(config.preferred_address)

    @staticmethod
    def _bluetooth_client(width: int, height: int) -> Mock:
        return Mock(
            connect=AsyncMock(),
            disconnect=AsyncMock(),
            get_device_info=Mock(return_value=Mock(width=width, height=height)),
            send_image=AsyncMock(),
            set_brightness=AsyncMock(),
        )

    def test_run_accepts_assistant_backend_overrides(self) -> None:
        args = build_parser().parse_args(
            [
                "run",
                "--assistant-backend",
                "opencode_cli",
                "--opencode-db-path",
                "/tmp/opencode.db",
            ]
        )

        config = config_from_args(args)

        self.assertEqual(config.assistant_backends, ("opencode_cli",))
        self.assertEqual(config.opencode_db_path, Path("/tmp/opencode.db"))

    def test_run_accepts_multiple_backend_flags(self) -> None:
        args = build_parser().parse_args(
            [
                "run",
                "--assistant-backend",
                "codex_desktop",
                "--assistant-backend",
                "vscode_copilot",
            ]
        )

        config = config_from_args(args)

        self.assertEqual(config.assistant_backends, ("codex_desktop", "vscode_copilot"))

    def test_run_accepts_vscode_backend_override(self) -> None:
        args = build_parser().parse_args(
            [
                "run",
                "--assistant-backend",
                "vscode_copilot",
                "--vscode-user-dir",
                "/tmp/vscode-code",
            ]
        )

        config = config_from_args(args)

        self.assertEqual(config.assistant_backends, ("vscode_copilot",))
        self.assertEqual(config.vscode_user_dir, Path("/tmp/vscode-code"))

    def test_status_uses_selected_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_db = Path(tmp) / "missing.db"
            stdout = io.StringIO()

            with contextlib.redirect_stdout(stdout):
                code = main(
                    [
                        "status",
                        "--assistant-backend",
                        "opencode_cli",
                        "--opencode-db-path",
                        str(missing_db),
                    ]
                )

            self.assertEqual(code, 0)
            self.assertIn("failed_offline: OpenCode state unavailable", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
