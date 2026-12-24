from __future__ import annotations

import asyncio
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from pixelpet.cli import build_parser, run_with_hot_reload
from pixelpet.config import load_config
from pixelpet.daemon import PixelPetDaemon
from pixelpet.led_driver import DisplayConnectionError, PixelDisplay, close_client, within
from pixelpet.pet_pack import load_pet


class StopLoop(Exception):
    pass


def client(**effects) -> Mock:
    mock = Mock(connect=AsyncMock(), disconnect=AsyncMock(), set_brightness=AsyncMock(), send_image=AsyncMock())
    mock._session._client = None
    mock.get_device_info.return_value = Mock(width=64, height=16)
    for name, effect in effects.items():
        getattr(mock, name).side_effect = effect
    return mock


class ReconnectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict("pixelpet.led_driver._retired", clear=True))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "config.toml"
        self.write("ONE")

    def write(self, address: str) -> None:
        cache = self.path.parent / "cache"
        self.path.write_text(
            f'[display]\naddress = "{address}"\nmode = "rate_limits"\ntheme = "bars"\nplayback = "stream"\n'
            f'[codex]\nhome = "{self.path.parent}"\n[marquee]\ncache_dir = "{cache}"\n'
        )

    def run_loop(self, clients: list[Mock], sleeps: int, on_sleep=lambda count: None) -> tuple[list[float], str, Mock]:
        delays: list[float] = []

        async def sleep(delay: float) -> None:
            delays.append(delay)
            on_sleep(len(delays))
            if len(delays) == sleeps:
                raise StopLoop

        config = load_config(self.path)
        daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id, config.assets_dir))
        args = build_parser().parse_args(["run", "--config", str(self.path)])
        output = io.StringIO()
        with (
            patch("pypixelcolor.AsyncClient", side_effect=clients) as connect,
            patch("pixelpet.cli.asyncio.sleep", sleep),
            contextlib.redirect_stdout(output),
            self.assertRaises(StopLoop),
        ):
            asyncio.run(run_with_hot_reload(args, daemon))
        return delays, output.getvalue(), connect

    def test_resends_a_static_screen_after_the_link_drops(self) -> None:
        dropped = client(send_image=[OSError("link lost")], disconnect=OSError("already gone"))
        restored = client()
        delays, output, _ = self.run_loop([dropped, restored], 3)
        self.assertEqual(delays, [1, 3.0, 3.0])
        restored.send_image.assert_awaited_once()
        self.assertEqual(output.count("link lost"), 1)
        self.assertIn("Display reconnected.", output)

    def test_waits_for_an_absent_panel_with_growing_delays(self) -> None:
        absent = [client(connect=OSError("not found")) for _ in range(7)]
        delays, output, _ = self.run_loop(absent, 7)
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual(output.count("not found"), 1)
        for attempt in absent:
            attempt.disconnect.assert_awaited_once()

    def test_config_edit_during_an_outage_selects_the_new_panel(self) -> None:
        clients = [client(connect=OSError("not found")), client()]
        _, _, connect = self.run_loop(clients, 2, lambda count: self.write("OTHER") if count == 1 else None)
        self.assertEqual([call.args[0] for call in connect.call_args_list], ["ONE", "OTHER"])

    def test_closes_the_link_when_a_clean_disconnect_hangs(self) -> None:
        async def stall() -> None:
            await asyncio.Event().wait()

        stalled = client(disconnect=stall)
        link = stalled._session._client = Mock(is_connected=True, disconnect=AsyncMock())

        async def close() -> None:
            display = PixelDisplay("ONE")
            await display.connect()
            await display.disconnect()

        with (
            patch("pypixelcolor.AsyncClient", return_value=stalled),
            patch("pixelpet.led_driver.DISCONNECT_TIMEOUT", 0.01),
        ):
            asyncio.run(close())
        link.disconnect.assert_awaited_once()

    def test_retries_when_a_connect_never_answers(self) -> None:
        async def stall() -> None:
            await asyncio.Event().wait()

        silent = client(connect=stall)
        restored = client()
        with patch("pixelpet.led_driver.CONNECT_TIMEOUT", 0.01):
            delays, output, _ = self.run_loop([silent, restored], 2)
        self.assertEqual(delays, [1, 3.0])
        restored.send_image.assert_awaited_once()
        self.assertIn("Display reconnected.", output)

    def test_withdraws_a_connect_request_that_is_still_pending(self) -> None:
        pending = client()
        peripheral = Mock(state=Mock(return_value=1))  # still connecting
        backend = Mock(_peripheral=peripheral)
        pending._session._client = Mock(is_connected=False, _backend=backend)

        asyncio.run(close_client(pending))
        backend._central_manager_delegate.central_manager.cancelPeripheralConnection_.assert_called_once_with(
            peripheral
        )

    def test_leaves_a_closed_link_alone(self) -> None:
        closed = client()
        backend = Mock(_peripheral=Mock(state=Mock(return_value=0)))
        closed._session._client = Mock(is_connected=False, _backend=backend)

        asyncio.run(close_client(closed))
        backend._central_manager_delegate.central_manager.cancelPeripheralConnection_.assert_not_called()

    def test_withdraws_a_late_link_after_an_intervening_retry(self) -> None:
        async def stall() -> None:
            await asyncio.Event().wait()

        state = 0
        late = client(connect=stall)
        peripheral = Mock(state=lambda: state)
        backend = Mock(_peripheral=peripheral)
        late._session._client = Mock(is_connected=False, _backend=backend)
        cancel = backend._central_manager_delegate.central_manager.cancelPeripheralConnection_

        def finish_disconnect(_peripheral: Mock) -> None:
            nonlocal state
            state = 0

        cancel.side_effect = finish_disconnect

        async def connect_if_advertising() -> None:
            if state == 2:
                raise OSError("panel is connected and no longer advertising")

        async def attempts() -> None:
            nonlocal state
            display = PixelDisplay("ONE")
            with self.assertRaisesRegex(DisplayConnectionError, "TimeoutError"):
                await display.connect()
            with self.assertRaises(DisplayConnectionError):
                await display.connect()
            cancel.assert_not_called()
            state = 2  # macOS links up after PixelPet gave up on it.
            await display.connect()
            cancel.assert_called_once_with(peripheral)

        with (
            patch("pixelpet.led_driver.CONNECT_TIMEOUT", 0.02),
            patch(
                "pypixelcolor.AsyncClient",
                side_effect=[
                    late,
                    client(connect=OSError("panel is not advertising yet")),
                    client(connect=connect_if_advertising),
                ],
            ),
        ):
            asyncio.run(attempts())

    def test_cancelling_a_connect_releases_its_pending_link(self) -> None:
        async def attempt() -> None:
            started = asyncio.Event()
            stopped = asyncio.Event()

            async def stall() -> None:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

            pending = client(connect=stall)
            peripheral = Mock(state=Mock(return_value=1))
            backend = Mock(_peripheral=peripheral)
            pending._session._client = Mock(is_connected=False, _backend=backend)
            cancel = backend._central_manager_delegate.central_manager.cancelPeripheralConnection_

            with patch("pypixelcolor.AsyncClient", return_value=pending):
                connect = asyncio.create_task(PixelDisplay("ONE").connect())
                await started.wait()
                connect.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await connect

            self.assertTrue(stopped.is_set())
            cancel.assert_called_once_with(peripheral)

        asyncio.run(attempt())

    def test_sweep_spares_a_link_in_use(self) -> None:
        live = client()
        backend = Mock(_peripheral=Mock(state=Mock(return_value=2)))
        live._session._client = Mock(is_connected=True, _backend=backend)

        async def two_displays() -> None:
            await PixelDisplay("ONE").connect()
            await PixelDisplay("TWO").connect()

        with patch("pypixelcolor.AsyncClient", side_effect=[live, client()]):
            asyncio.run(two_displays())
        backend._central_manager_delegate.central_manager.cancelPeripheralConnection_.assert_not_called()

    def test_sweep_spares_a_display_still_initializing(self) -> None:
        async def two_displays() -> None:
            setting_brightness = asyncio.Event()
            release_brightness = asyncio.Event()

            async def set_brightness(_level: int) -> None:
                setting_brightness.set()
                await release_brightness.wait()

            first = client(set_brightness=set_brightness)
            peripheral = Mock(state=Mock(return_value=2))
            backend = Mock(_peripheral=peripheral)
            first._session._client = Mock(is_connected=True, _backend=backend)
            cancel = backend._central_manager_delegate.central_manager.cancelPeripheralConnection_

            with patch("pypixelcolor.AsyncClient", side_effect=[first, client()]):
                connect = asyncio.create_task(PixelDisplay("ONE").connect())
                await setting_brightness.wait()
                try:
                    await PixelDisplay("TWO").connect()
                    cancel.assert_not_called()
                finally:
                    release_brightness.set()
                    await connect

        asyncio.run(two_displays())

    def test_gives_up_on_a_call_that_ignores_cancellation(self) -> None:
        released = asyncio.Event()

        async def stubborn() -> None:
            while not released.is_set():
                try:
                    await released.wait()
                except asyncio.CancelledError:
                    continue

        async def attempt() -> None:
            with self.assertRaises(TimeoutError):
                await within(stubborn(), 0.01)
            released.set()

        asyncio.run(attempt())

    def test_stalled_transfer_times_out(self) -> None:
        async def stall(*args, **kwargs) -> None:
            await asyncio.Event().wait()

        display = PixelDisplay("ONE")
        with (
            patch("pypixelcolor.AsyncClient", return_value=client(send_image=stall)),
            patch("pixelpet.led_driver.IMAGE_TIMEOUT", 0.01),
            self.assertRaisesRegex(DisplayConnectionError, "TimeoutError"),
        ):
            asyncio.run(display.show_image(self.path))


if __name__ == "__main__":
    unittest.main()
