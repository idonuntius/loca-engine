"""Native RSD tunnel management.

On macOS, pymobiledevice3's :class:`NativeRemotedTunnel` piggybacks Apple's own device
tunnel (via ``remotepairingd``) and needs **no root**. We open it **in-process** and keep
the connected :class:`RemoteServiceDiscoveryService` for the session's lifetime; DVT
services are then opened through that same RSD.

We used to run ``pymobiledevice3 remote start-tunnel --native`` as a child process and
reconnect to the ``RSD Address`` / ``RSD Port`` it printed. That breaks on iOS 27: the
device keeps a single RSD connection per tunnel and moves it to a new port whenever
``remoted`` redials, so the printed port is already closed (``Connection refused``), and
iOS 27.2+ also tears down the services of an RSD handshake that does not present
``remoted``'s peer UUID. :class:`NativeRemotedTunnel` handles both (it re-scans the live
port and sends the right handshake UUID), so we use the RSD it hands back directly.
"""

from __future__ import annotations

import asyncio
import logging

from pymobiledevice3.remote.native_tunnel import NativeRemotedTunnel
from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService

from ...domain.errors import EngineError, EngineErrorCode

logger = logging.getLogger(__name__)

_TUNNEL_TIMEOUT_S = 20.0


class NativeTunnel:
    """A root-free macOS native RSD tunnel held open in-process."""

    def __init__(self, udid: str | None = None) -> None:
        self._udid = udid
        self._tunnel: NativeRemotedTunnel | None = None
        self.rsd: RemoteServiceDiscoveryService | None = None

    async def start(self) -> RemoteServiceDiscoveryService:
        tunnel = NativeRemotedTunnel(serial=self._udid)
        try:
            rsd = await asyncio.wait_for(tunnel.aopen(), _TUNNEL_TIMEOUT_S)
        except TimeoutError:
            await self._safe_close(tunnel)
            raise EngineError(
                EngineErrorCode.RSD_TUNNEL_UNAVAILABLE,
                "timed out establishing the RSD tunnel",
                remedy="Unlock and trust the iPhone, enable Developer Mode, then retry.",
            ) from None
        except Exception as exc:  # noqa: BLE001 - translate any library failure
            logger.warning("native tunnel failed: %r", exc)
            await self._safe_close(tunnel)
            raise EngineError(
                EngineErrorCode.RSD_TUNNEL_UNAVAILABLE,
                "could not establish the RSD tunnel",
                remedy="Unlock and trust the iPhone, enable Developer Mode, then retry.",
            ) from None
        self._tunnel = tunnel
        self.rsd = rsd
        logger.info("native tunnel up udid=%s rsd=%s:%s", self._udid, *rsd.service.address)
        return rsd

    @property
    def alive(self) -> bool:
        return self._tunnel is not None and self.rsd is not None

    async def stop(self) -> None:
        tunnel, self._tunnel, self.rsd = self._tunnel, None, None
        if tunnel is not None:
            await self._safe_close(tunnel)

    @staticmethod
    async def _safe_close(tunnel: NativeRemotedTunnel) -> None:
        try:
            await asyncio.wait_for(tunnel.aclose(), timeout=5)
        except Exception:  # noqa: BLE001 - best-effort release of the tunnel assertion
            logger.warning("error closing native tunnel", exc_info=True)
