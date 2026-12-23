from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

SQUARE_SIZE = (32, 32)
WIDE_SIZE = (64, 16)
DISCONNECT_TIMEOUT = 5
CONNECT_TIMEOUT = 30
COMMAND_TIMEOUT = 10
IMAGE_TIMEOUT = 15
GIF_TIMEOUT = 120


class DisplayError(RuntimeError):
    pass


class DisplayConnectionError(DisplayError):
    """The panel is unreachable, which may be temporary."""


def describe(exc: Exception) -> str:
    return str(exc) or type(exc).__name__


async def within(awaitable: Any, seconds: float) -> Any:
    """Wait at most `seconds` for a Bluetooth call.

    asyncio.wait_for also waits for the cancelled call to finish, and a CoreBluetooth
    reply that never arrives would make it wait forever. Give up on the call instead.
    """
    task = asyncio.ensure_future(awaitable)
    done, _ = await asyncio.wait({task}, timeout=seconds)
    if not done:
        task.cancel()
        task.add_done_callback(_ignore_result)
        raise TimeoutError
    return task.result()


def _ignore_result(task: asyncio.Future) -> None:
    if not task.cancelled():
        task.exception()


# Every panel client this process opened, with how many sweeps found it without a link.
_opened: dict[Any, int] = {}
# Clients a display is using right now.
_in_use: set[int] = set()
SWEEPS_WITHOUT_LINK = 3


def link_of(client: Any) -> Any:
    return getattr(getattr(client, "_session", None), "_client", None)


def release_stale_links() -> None:
    """Withdraw any link an earlier client still holds or is still trying to open.

    A cancelled connect can reach macOS after that client was closed, and the link
    then hides the panel from every later attempt. Only the client that opened a
    link can close it, so sweep them all before connecting again.
    """
    for client in list(_opened):
        if id(client) in _in_use:
            continue
        peripheral = getattr(getattr(link_of(client), "_backend", None), "_peripheral", None)
        if peripheral is None:
            _opened[client] += 1
            if _opened[client] >= SWEEPS_WITHOUT_LINK:
                del _opened[client]
            continue
        try:
            closed = peripheral.state() == 0
        except Exception:
            closed = True
        if closed:
            del _opened[client]
        else:
            withdraw_connect_request(link_of(client))


async def close_client(client: Any) -> None:
    # pypixelcolor stops notifications before it closes the link. After the computer
    # sleeps, that step can hang, so close the link itself too. A link left open
    # keeps the panel from advertising, and no reconnect can find it.
    link = link_of(client)
    try:
        await within(client.disconnect(), DISCONNECT_TIMEOUT)
    except Exception:
        pass
    try:
        if link is not None and link.is_connected:
            await within(link.disconnect(), DISCONNECT_TIMEOUT)
    except Exception:
        pass
    withdraw_connect_request(link)


def withdraw_connect_request(link: Any) -> None:
    # bleak only withdraws its connect request when its own timeout fires. When we
    # cancel a connect, macOS keeps trying, links up once the panel advertises, and
    # holds that link with nobody using it. Withdraw the request, whatever its state.
    backend = getattr(link, "_backend", None)
    peripheral = getattr(backend, "_peripheral", None)
    delegate = getattr(backend, "_central_manager_delegate", None)
    if peripheral is None or delegate is None:
        return
    try:
        if peripheral.state() != 0:  # CBPeripheralStateDisconnected
            delegate.central_manager.cancelPeripheralConnection_(peripheral)
    except Exception:
        pass


class PixelDisplay:
    def __init__(
        self,
        address: str,
        brightness: int | None = 20,
        save_slot: int | None = None,
        allow_non_32: bool = False,
    ) -> None:
        self.address = address
        self.brightness = brightness
        self.save_slot = save_slot
        self.allow_non_32 = allow_non_32
        self.size = SQUARE_SIZE
        self._client: Any | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        if self._client is not None:
            return
        try:
            from pypixelcolor import AsyncClient
        except ImportError as exc:
            raise DisplayError("pypixelcolor is not installed. Run `pip install -e .`.") from exc

        release_stale_links()
        client = AsyncClient(self.address)
        _opened[client] = 0
        try:
            await within(client.connect(), CONNECT_TIMEOUT)
        except Exception as exc:
            # A half-open link would keep the panel from advertising again.
            await close_client(client)
            raise DisplayConnectionError(f"Could not connect to display {self.address}: {describe(exc)}") from exc
        try:
            info = client.get_device_info()
            width = int(getattr(info, "width", 0) or 0)
            height = int(getattr(info, "height", 0) or 0)
            if not self.allow_non_32 and (width, height) not in (SQUARE_SIZE, WIDE_SIZE):
                raise DisplayError(f"Expected a 32x32 or 64x16 display, got {width}x{height}.")
            if self.brightness is not None:
                await within(client.set_brightness(int(self.brightness)), COMMAND_TIMEOUT)
        except Exception as exc:
            await close_client(client)
            if isinstance(exc, DisplayError):
                raise
            raise DisplayConnectionError(f"Could not initialize display {self.address}: {describe(exc)}") from exc
        if width > 0 and height > 0:
            self.size = (width, height)
        self._client = client
        _in_use.add(id(client))

    async def disconnect(self) -> None:
        if self._client is None:
            return
        client, self._client = self._client, None
        _in_use.discard(id(client))
        await close_client(client)

    async def blank(self, cache_dir: Path) -> None:
        from PIL import Image

        await self.connect()
        cache_dir.mkdir(parents=True, exist_ok=True)
        width, height = self.size
        path = cache_dir / f"blank-{width}x{height}.png"
        Image.new("RGB", self.size, "black").save(path)
        await self.show_image(path)

    async def show_gif(self, path: Path) -> None:
        if self._client is None:
            await self.connect()
        if self._client is None:
            raise DisplayError("Display client is not connected.")
        async with self._lock:
            try:
                if self.save_slot is not None and self.save_slot > 0:
                    await within(
                        self._client.send_image(str(path), resize_method="fit", save_slot=self.save_slot), GIF_TIMEOUT
                    )
                    await within(self._client.show_slot(self.save_slot), COMMAND_TIMEOUT)
                else:
                    await within(self._client.send_image(str(path), resize_method="fit"), GIF_TIMEOUT)
            except Exception as exc:
                raise DisplayConnectionError(f"Could not send GIF to display: {path}: {describe(exc)}") from exc

    async def show_image(self, path: Path) -> None:
        if self._client is None:
            await self.connect()
        if self._client is None:
            raise DisplayError("Display client is not connected.")
        async with self._lock:
            try:
                await within(self._client.send_image(str(path), resize_method="fit"), IMAGE_TIMEOUT)
            except Exception as exc:
                raise DisplayConnectionError(f"Could not send image to display: {path}: {describe(exc)}") from exc


class DryRunDisplay:
    size = SQUARE_SIZE

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def show_gif(self, path: Path) -> None:
        print(f"dry-run display: {path}")

    async def show_image(self, path: Path) -> None:
        print(f"dry-run display frame: {path}")
