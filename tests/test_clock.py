"""The service after a power cut: the clock is hours behind until the network has set it."""

import logging
import shlex
import signal
from pathlib import Path

import numpy as np
import pytest

from barklog import cli, clock, notify
from barklog import config as configuration
from barklog.capture import Window
from barklog.classify import WINDOW, Result
from barklog.store import Store

SERVICE = Path(__file__).parent.parent / "systemd" / "barklog.service"
RIGHT = 1_800_000_000.0
BEHIND = 6 * 3600


class Computer:
    """Its clock is wrong until the network comes, `network_after` seconds after the start."""

    def __init__(self, network_after):
        self.uptime = 0.0
        self.network_after = network_after

    def synced(self):
        return self.uptime >= self.network_after

    def time(self):
        return RIGHT + self.uptime - (0 if self.synced() else BEHIND)

    def monotonic(self):
        return self.uptime

    def sleep(self, seconds):
        self.uptime += seconds


@pytest.fixture
def start_service(tmp_path, monkeypatch):
    """Runs the command of the real service file while a dog barks all the time, for a minute."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(cli, "download_model", lambda: None)
    monkeypatch.setattr(cli, "Classifier", lambda **_: lambda samples, floors: Result(0.9, "Dog"))
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    (command,) = [x for x in SERVICE.read_text().splitlines() if x.startswith("ExecStart=")]

    def start(computer):
        def microphone(device):
            for _ in range(120):
                yield Window(computer.time(), np.full(WINDOW, 0.1, np.float32))
                computer.sleep(0.5)

        monkeypatch.setattr(cli, "microphone", microphone)
        monkeypatch.setattr(clock, "time", computer)
        monkeypatch.setattr(clock, "is_set", computer.synced)
        assert cli.main(shlex.split(command)[1:]) == 0
        return Store(configuration.Config().database)

    return start


def test_nothing_is_logged_at_a_wrong_time(start_service, caplog):
    caplog.set_level(logging.INFO)
    store = start_service(Computer(network_after=600))
    (bout,) = store.bouts(0, 1e11)
    assert bout.start == RIGHT + 600
    assert store.listened(0, 1e11) == pytest.approx(60, abs=1)  # and not the wait
    messages = [r.getMessage() for r in caplog.records]
    assert "NOT LISTENING YET" in messages[0]
    assert messages[1] == "the clock is set"
    assert messages[2].startswith("listening")


def test_a_clock_that_is_set_means_no_wait(start_service, caplog):
    store = start_service(Computer(network_after=0))
    assert store.bouts(0, 1e11)[0].start == RIGHT
    assert "NOT LISTENING" not in caplog.text


def test_it_keeps_saying_that_the_network_is_missing(start_service, caplog):
    start_service(Computer(network_after=3 * 3600 + 60))
    reminders = [r.getMessage() for r in caplog.records if "STILL NOT" in r.getMessage()]
    assert [m.split(":")[0] for m in reminders] == [
        f"STILL NOT LISTENING after {hours} h" for hours in (1, 2, 3)
    ]


def test_nobody_is_told_that_it_is_online_during_the_wait(start_service, monkeypatch):
    computer = Computer(network_after=600)
    connected = []

    class Recorder(notify.Notifier):
        def __init__(self, config):
            connected.append(computer.uptime)  # with MQTT on, this says "online"
            super().__init__(config)

    monkeypatch.setattr(notify, "Notifier", Recorder)
    start_service(computer)
    assert connected == [600]


def test_stopping_during_the_wait(start_service, caplog):
    caplog.set_level(logging.INFO)
    computer = Computer(network_after=600)

    def stopped(seconds):
        raise KeyboardInterrupt

    computer.sleep = stopped
    store = start_service(computer)
    assert caplog.records[-1].getMessage() == "stopped"
    assert store.listened(0, 1e11) == 0


@pytest.mark.parametrize(
    ("file", "kernel", "hardware", "expected"),
    [
        (False, clock.TIME_ERROR, None, False),  # a Pi 4 after a power cut
        (False, clock.TIME_ERROR, "120\n", False),  # a Pi 5 without a battery
        (False, clock.TIME_ERROR, f"{RIGHT + 1:.0f}\n", True),  # with one, and no network
        (False, -1, None, True),  # the system refuses to say: better to listen than wait forever
        (False, 0, None, True),  # set by something other than systemd-timesyncd
        (True, clock.TIME_ERROR, None, True),  # restarted when the network has been gone for hours
    ],
)
def test_when_the_clock_counts_as_set(tmp_path, monkeypatch, file, kernel, hardware, expected):
    synced, rtc = tmp_path / "synchronized", tmp_path / "since_epoch"
    if file:
        synced.touch()
    if hardware:
        rtc.write_text(hardware)
    monkeypatch.setattr(clock.sys, "platform", "linux")
    monkeypatch.setattr(clock, "SYNCED", synced)
    monkeypatch.setattr(clock, "HARDWARE_CLOCK", rtc)
    monkeypatch.setattr(clock, "_kernel_state", lambda: kernel)
    monkeypatch.setattr(clock, "time", Computer(network_after=0))
    assert clock.is_set() is expected


@pytest.mark.skipif(clock.sys.platform != "linux", reason="only Linux has adjtimex")
def test_the_kernel_answers():
    # Python has no adjtimex to compare with, so this only shows that the call works.
    assert 0 <= clock._kernel_state() <= clock.TIME_ERROR
