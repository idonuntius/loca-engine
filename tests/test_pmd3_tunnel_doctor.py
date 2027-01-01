"""Native tunnel error translation and the Doctor's Location Simulation probe, with the
pymobiledevice3 tunnel / DVT channel faked out (no device required)."""

import asyncio

import pytest

from loca_engine.backends.pmd3 import backend as backend_mod
from loca_engine.backends.pmd3 import diagnostics as diag
from loca_engine.backends.pmd3 import tunnel as tunnel_mod
from loca_engine.backends.pmd3.backend import Pmd3Backend
from loca_engine.backends.pmd3.tunnel import NativeTunnel
from loca_engine.domain.errors import EngineError, EngineErrorCode
from loca_engine.domain.models import DiagnosticStatus


class _FakeRsd:
    class service:  # noqa: N801 - mirrors RemoteServiceDiscoveryService.service
        address = ("fd00::1", 1234)


class _FakeNativeRemotedTunnel:
    fail_with: BaseException | None = None
    hang = False
    closed = 0

    def __init__(self, serial=None) -> None:
        self.serial = serial

    async def aopen(self):
        if self.hang:
            await asyncio.sleep(10)
        if self.fail_with is not None:
            raise self.fail_with
        return _FakeRsd()

    async def aclose(self) -> None:
        _FakeNativeRemotedTunnel.closed += 1


@pytest.fixture
def fake_native(monkeypatch: pytest.MonkeyPatch):
    _FakeNativeRemotedTunnel.fail_with = None
    _FakeNativeRemotedTunnel.hang = False
    _FakeNativeRemotedTunnel.closed = 0
    monkeypatch.setattr(tunnel_mod, "NativeRemotedTunnel", _FakeNativeRemotedTunnel)
    return _FakeNativeRemotedTunnel


async def test_tunnel_start_returns_the_connected_rsd(fake_native):
    tunnel = NativeTunnel("udid")
    rsd = await tunnel.start()
    assert isinstance(rsd, _FakeRsd)
    assert tunnel.alive
    await tunnel.stop()
    assert not tunnel.alive
    assert fake_native.closed == 1


async def test_tunnel_failure_is_a_typed_error_without_raw_text(fake_native):
    fake_native.fail_with = ConnectionRefusedError(61, "Connection refused")
    with pytest.raises(EngineError) as info:
        await NativeTunnel("udid").start()
    assert info.value.code is EngineErrorCode.RSD_TUNNEL_UNAVAILABLE
    assert "Errno" not in info.value.message
    assert fake_native.closed == 1  # the half-open assertion is released


async def test_tunnel_timeout_is_a_typed_error(fake_native, monkeypatch: pytest.MonkeyPatch):
    fake_native.hang = True
    monkeypatch.setattr(tunnel_mod, "_TUNNEL_TIMEOUT_S", 0.05)
    with pytest.raises(EngineError) as info:
        await NativeTunnel("udid").start()
    assert info.value.code is EngineErrorCode.RSD_TUNNEL_UNAVAILABLE


# --- Location Simulation probe --------------------------------------------------


class _FakeDvt:
    mode = "ok"  # ok | refuse | hang
    opened = 0

    def __init__(self, *_args) -> None:
        pass

    async def __aenter__(self):
        if _FakeDvt.mode == "refuse":
            raise ConnectionRefusedError(61, "Connection refused")
        if _FakeDvt.mode == "hang":
            await asyncio.sleep(10)
        _FakeDvt.opened += 1
        return self

    async def __aexit__(self, *_exc) -> None:
        return None


class _FakeSim(_FakeDvt):
    async def __aenter__(self):
        return self


@pytest.fixture
def fake_dvt(monkeypatch: pytest.MonkeyPatch):
    _FakeDvt.mode = "ok"
    _FakeDvt.opened = 0
    monkeypatch.setattr(diag, "DvtProvider", _FakeDvt)
    monkeypatch.setattr(diag, "LocationSimulation", _FakeSim)
    return _FakeDvt


async def test_probe_ok_when_the_channel_opens(fake_dvt):
    check = await diag.probe_location_simulation(object())
    assert check.status is DiagnosticStatus.OK
    assert fake_dvt.opened == 1


async def test_probe_fails_when_the_channel_is_refused(fake_dvt):
    fake_dvt.mode = "refuse"
    check = await diag.probe_location_simulation(object())
    assert check.status is DiagnosticStatus.FAIL
    assert check.remedy
    assert "Errno" not in (check.detail or "")


async def test_probe_fails_on_timeout(fake_dvt):
    fake_dvt.mode = "hang"
    check = await diag.probe_location_simulation(object(), timeout=0.05)
    assert check.status is DiagnosticStatus.FAIL


# --- Doctor wiring in Pmd3Backend -----------------------------------------------


class _CountingTunnel:
    started = 0
    fail = False

    def __init__(self, udid=None) -> None:
        self.alive = False

    async def start(self):
        if _CountingTunnel.fail:
            raise EngineError(EngineErrorCode.RSD_TUNNEL_UNAVAILABLE, "no tunnel")
        _CountingTunnel.started += 1
        self.alive = True
        return object()

    async def stop(self) -> None:
        self.alive = False


@pytest.fixture
def counting_tunnel(monkeypatch: pytest.MonkeyPatch):
    _CountingTunnel.started = 0
    _CountingTunnel.fail = False
    monkeypatch.setattr(backend_mod, "NativeTunnel", _CountingTunnel)
    return _CountingTunnel


def _statuses(checks):
    return {c.id: c.status for c in checks}


async def test_doctor_reports_ok_only_after_the_channel_opens(counting_tunnel, fake_dvt):
    checks = await Pmd3Backend()._tunnel_checks_locked("udid")
    assert _statuses(checks) == {
        "rsd_tunnel": DiagnosticStatus.OK,
        "location_simulation": DiagnosticStatus.OK,
    }
    assert counting_tunnel.started == 1


async def test_doctor_retries_on_a_fresh_tunnel_then_reports_fail(counting_tunnel, fake_dvt):
    fake_dvt.mode = "refuse"
    checks = await Pmd3Backend()._tunnel_checks_locked("udid")
    assert _statuses(checks)["location_simulation"] is DiagnosticStatus.FAIL
    assert counting_tunnel.started == 2  # reused, then one fresh-tunnel retry


async def test_doctor_reports_tunnel_failure(counting_tunnel, fake_dvt):
    counting_tunnel.fail = True
    checks = await Pmd3Backend()._tunnel_checks_locked("udid")
    assert _statuses(checks) == {
        "rsd_tunnel": DiagnosticStatus.FAIL,
        "location_simulation": DiagnosticStatus.UNKNOWN,
    }
