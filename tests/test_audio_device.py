"""Громкость следует за сменой устройства вывода (без настоящего звука)."""

from __future__ import annotations

import sys

import pytest

import audio_volume
from audio_volume import MasterVolume


class FakeSystem:
    """Подменяет COM-вызовы: «текущее устройство» задаётся строкой."""

    def __init__(self, device: str | None) -> None:
        self.device = device
        self.released: list = []
        self.activated: list[str] = []

    def install(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(audio_volume.ctypes, "windll", _FakeDll(), raising=False)
        monkeypatch.setattr(audio_volume, "_release", self._release)
        monkeypatch.setattr(MasterVolume, "_default_device", staticmethod(self._default))
        monkeypatch.setattr(MasterVolume, "_read_device_id", staticmethod(lambda d: d[1]))
        monkeypatch.setattr(MasterVolume, "_activate", staticmethod(self._activate))

    def _default(self):
        if self.device is None:
            raise OSError("нет устройств вывода")
        return ("device", self.device)

    def _activate(self, device):
        self.activated.append(device[1])
        return ("endpoint", device[1])

    def _release(self, obj) -> None:
        if obj:
            self.released.append(obj)


class _FakeDll:
    class ole32:
        @staticmethod
        def CoInitializeEx(*_args):
            return 0


@pytest.fixture
def system(monkeypatch):
    fake = FakeSystem("speakers")
    fake.install(monkeypatch)
    return fake


def test_same_device_is_opened_once(system) -> None:
    volume = MasterVolume()
    volume.sync_device()
    volume.sync_device()
    assert system.activated == ["speakers"]


def test_switches_to_new_default_device_and_releases_old(system) -> None:
    volume = MasterVolume()
    system.device = "headphones"
    volume.sync_device()
    assert system.activated == ["speakers", "headphones"]
    assert volume._endpoint == ("endpoint", "headphones")
    assert ("endpoint", "speakers") in system.released


def test_device_handles_are_released(system) -> None:
    volume = MasterVolume()
    volume.sync_device()
    assert system.released.count(("device", "speakers")) == 2


def test_no_device_then_device_appears(system) -> None:
    system.device = None
    volume = MasterVolume()
    assert not volume.available
    system.device = "headphones"
    volume.sync_device()
    assert volume.available


def test_device_removed_makes_volume_unavailable(system) -> None:
    volume = MasterVolume()
    system.device = None
    volume.sync_device()
    assert not volume.available
    assert ("endpoint", "speakers") in system.released


def test_failed_set_resyncs_and_retries(system, monkeypatch) -> None:
    volume = MasterVolume()
    system.device = "headphones"
    calls: list = []

    def fake_set(self, level):
        calls.append(self._endpoint[1])
        return self._endpoint[1] == "headphones"  # старое устройство уже отключено

    monkeypatch.setattr(MasterVolume, "_set_scalar", fake_set)
    assert volume.set(0.5) is True
    assert calls == ["speakers", "headphones"]
