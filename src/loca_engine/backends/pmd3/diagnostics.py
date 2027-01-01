"""Connection Doctor checks for the pymobiledevice3 backend.

Split in two so the backend can drive them around a single, reused RSD tunnel:

* :func:`lockdown_checks` — connected / trusted / Developer Mode / DDI (no tunnel).
* :func:`probe_location_simulation` — opens (and closes) a Location Simulation channel
  over the backend's *existing* tunnel RSD (never starts its own — starting a second
  native tunnel conflicts with the one the backend already holds).

Each check is an explicit :class:`DiagnosticCheck` with a status and, when not OK, a
short remedy. Raw exception strings are never surfaced.
"""

from __future__ import annotations

import asyncio
import logging

from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation
from pymobiledevice3.services.mobile_image_mounter import PersonalizedImageMounter
from pymobiledevice3.usbmux import list_devices as usbmux_list_devices

from ...domain.models import DiagnosticCheck, DiagnosticStatus

logger = logging.getLogger(__name__)

LOCATION_PROBE_TIMEOUT_S = 12.0


def _ok(id: str, title: str, detail: str | None = None) -> DiagnosticCheck:
    return DiagnosticCheck(id=id, title=title, status=DiagnosticStatus.OK, detail=detail)


def _fail(id: str, title: str, detail: str, remedy: str) -> DiagnosticCheck:
    return DiagnosticCheck(
        id=id, title=title, status=DiagnosticStatus.FAIL, detail=detail, remedy=remedy
    )


def _unknown(id: str, title: str, detail: str) -> DiagnosticCheck:
    return DiagnosticCheck(id=id, title=title, status=DiagnosticStatus.UNKNOWN, detail=detail)


def status_of(checks: list[DiagnosticCheck], check_id: str) -> DiagnosticStatus | None:
    return next((c.status for c in checks if c.id == check_id), None)


async def lockdown_checks(udid: str) -> list[DiagnosticCheck]:
    """Checks 1–4: connected, trusted, Developer Mode, Developer Disk Image."""
    checks: list[DiagnosticCheck] = []

    serials = {getattr(d, "serial", None) for d in await usbmux_list_devices()}
    if udid not in serials:
        checks.append(
            _fail(
                "device_connected",
                "Device connected",
                "the device is not visible over USB",
                "Reconnect the iPhone with a data-capable cable.",
            )
        )
        return checks
    checks.append(_ok("device_connected", "Device connected"))

    try:
        lockdown = await create_using_usbmux(serial=udid, autopair=False)
    except Exception as exc:  # noqa: BLE001
        logger.debug("trust check failed for %s: %s", udid, exc)
        checks.append(
            _fail(
                "trusted",
                "Trusted",
                "this Mac is not trusted by the device",
                "Unlock the iPhone and tap “Trust” when prompted, then enter the passcode.",
            )
        )
        return checks
    checks.append(_ok("trusted", "Trusted"))

    # Always close the lockdown connection: leaking them eventually wedges lockdownd.
    try:
        await _append_developer_checks(lockdown, checks)
    finally:
        await _safe_close(lockdown)

    return checks


async def _append_developer_checks(lockdown, checks: list[DiagnosticCheck]) -> None:
    try:
        dev_mode = await lockdown.get_developer_mode_status()
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _unknown("developer_mode", "Developer Mode enabled", f"could not read: {exc}")
        )
    else:
        if dev_mode:
            checks.append(_ok("developer_mode", "Developer Mode enabled"))
        else:
            checks.append(
                _fail(
                    "developer_mode",
                    "Developer Mode enabled",
                    "Developer Mode is off",
                    "On the iPhone: Settings → Privacy & Security → Developer Mode → On, "
                    "then restart the device.",
                )
            )

    # Close the mounter's own service connection too (closing lockdown doesn't): a leaked
    # one makes the next image-mounter request hang while a location session is live.
    try:
        async with PersonalizedImageMounter(lockdown) as mounter:
            mounted = await mounter.is_image_mounted(mounter.IMAGE_TYPE)
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _unknown("ddi_mounted", "Developer Disk Image ready", f"could not determine: {exc}")
        )
    else:
        if mounted:
            checks.append(_ok("ddi_mounted", "Developer Disk Image ready"))
        else:
            checks.append(
                _fail(
                    "ddi_mounted",
                    "Developer Disk Image ready",
                    "no Developer Disk Image is mounted",
                    "Open Xcode with the device connected once (or run any Xcode build) so "
                    "it mounts the Developer Disk Image.",
                )
            )


async def _safe_close(lockdown) -> None:
    try:
        await lockdown.close()
    except Exception:  # noqa: BLE001
        pass


def unresponsive_checks() -> list[DiagnosticCheck]:
    """The device is plugged in but not answering developer requests in time."""
    return [
        _ok("device_connected", "Device connected"),
        _fail(
            "trusted",
            "Device responding",
            "the device did not answer developer requests in time",
            "Unlock the iPhone and keep it unlocked; if it stays stuck, unplug and "
            "replug the cable, then retry.",
        ),
    ]


def tunnel_unavailable_checks(detail: str) -> list[DiagnosticCheck]:
    return [
        _fail(
            "rsd_tunnel",
            "RSD tunnel available",
            detail,
            "Ensure Developer Mode is on and the device is unlocked, then retry.",
        ),
        _unknown("location_simulation", "Location Simulation available", "skipped: no tunnel"),
    ]


def rsd_tunnel_ok_check() -> DiagnosticCheck:
    return _ok("rsd_tunnel", "RSD tunnel available")


def services_ok_checks(location_detail: str | None = None) -> list[DiagnosticCheck]:
    """RSD tunnel + Location Simulation are ready (e.g. proven by a live session)."""
    return [
        rsd_tunnel_ok_check(),
        _ok("location_simulation", "Location Simulation available", location_detail),
    ]


async def probe_location_simulation(
    rsd: RemoteServiceDiscoveryService, *, timeout: float = LOCATION_PROBE_TIMEOUT_S
) -> DiagnosticCheck:
    """Check 6: actually open a Location Simulation channel over ``rsd``, then close it.

    No location is sent. A tunnel alone does not prove the channel opens (iOS 27 refused
    it while the tunnel looked fine), so Doctor must not report OK without this.
    """
    title = "Location Simulation available"
    remedy = (
        "Unlock the iPhone and keep it unlocked; make sure Developer Mode is on and the "
        "Developer Disk Image is mounted, then re-run Connection Doctor."
    )

    async def _open_and_close() -> None:
        async with DvtProvider(rsd) as dvt, LocationSimulation(dvt):
            pass

    try:
        await asyncio.wait_for(_open_and_close(), timeout)
    except TimeoutError:
        return _fail("location_simulation", title, "timed out opening the location channel", remedy)
    except Exception as exc:  # noqa: BLE001 - never surface raw library errors
        logger.warning("location simulation probe failed: %r", exc)
        return _fail("location_simulation", title, "could not open the location channel", remedy)
    return _ok("location_simulation", title, "channel opened")
