from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from pixelpet.led_driver import DisplayError, PixelDisplay


class LedDriverTest(unittest.TestCase):
    def test_detects_wide_display_and_blanks_at_native_size(self) -> None:
        client = FakeClient(width=64, height=16)
        display = PixelDisplay("test-address", brightness=None)
        with tempfile.TemporaryDirectory() as tmp, patch("pypixelcolor.AsyncClient", return_value=client):
            asyncio.run(display.blank(Path(tmp)))

            self.assertEqual(display.size, (64, 16))
            path, _, _ = client.sent[0]
            with Image.open(path) as image:
                self.assertEqual(image.size, (64, 16))
                self.assertIsNone(image.getbbox())

    def test_unsupported_display_is_disconnected(self) -> None:
        client = FakeClient(width=64, height=64)
        display = PixelDisplay("test-address", brightness=None)
        with patch("pypixelcolor.AsyncClient", return_value=client):
            with self.assertRaisesRegex(DisplayError, "got 64x64"):
                asyncio.run(display.connect())
        self.assertFalse(client.connected)

    def test_save_slot_upload_shows_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.gif"
            path.write_bytes(b"GIF89a")
            client = FakeClient()
            display = PixelDisplay("test-address", save_slot=1)
            display._client = client

            asyncio.run(display.show_gif(path))

            self.assertEqual(client.sent, [(str(path), "fit", 1)])
            self.assertEqual(client.shown, [1])

    def test_frame_upload_ignores_save_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "frame.png"
            path.write_bytes(b"PNG")
            client = FakeClient()
            display = PixelDisplay("test-address", save_slot=1)
            display._client = client

            asyncio.run(display.show_image(path))

            self.assertEqual(client.sent, [(str(path), "fit", None)])
            self.assertEqual(client.shown, [])

    def test_temp_upload_does_not_show_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.gif"
            path.write_bytes(b"GIF89a")
            client = FakeClient()
            display = PixelDisplay("test-address")
            display._client = client

            asyncio.run(display.show_gif(path))

            self.assertEqual(client.sent, [(str(path), "fit", None)])
            self.assertEqual(client.shown, [])


class FakeClient:
    def __init__(self, width: int = 32, height: int = 32) -> None:
        self.width = width
        self.height = height
        self.connected = False
        self.sent: list[tuple[str, str, int | None]] = []
        self.shown: list[int] = []

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    def get_device_info(self) -> FakeClient:
        return self

    async def send_image(self, path: str, resize_method: str, save_slot: int | None = None) -> None:
        self.sent.append((path, resize_method, save_slot))

    async def show_slot(self, slot: int) -> None:
        self.shown.append(slot)


if __name__ == "__main__":
    unittest.main()
