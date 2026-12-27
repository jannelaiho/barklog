"""Whether the computer's clock can be trusted. Most Raspberry Pis forget the time without power."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

# systemd-timesyncd creates this when it has set the clock, and it is gone after a reboot.
SYNCED = Path("/run/systemd/timesync/synchronized")
HARDWARE_CLOCK = Path("/sys/class/rtc/rtc0/since_epoch")
TIME_ERROR = 5  # what adjtimex answers while the clock is not synchronised
REMIND_SECONDS = 3600


def wait_until_set() -> None:
    """Return once the clock is right. Until then, say so in the log now and then."""
    if is_set():
        return
    log.warning(
        "NOT LISTENING YET: this computer has not fetched the time since it started, so barks "
        "would be logged at wrong times. Waiting for it, `timedatectl` shows more."
    )
    began = reminded = time.monotonic()
    while not is_set():
        time.sleep(1)
        now = time.monotonic()
        if now - reminded >= REMIND_SECONDS:
            reminded = now
            log.warning(
                "STILL NOT LISTENING after %.0f h: the time has not been fetched. "
                "Is the network connected, does it let NTP through, and is NTP active in `timedatectl`?",
                (now - began) / 3600,
            )
    log.info("the clock is set")


def is_set() -> bool:
    if sys.platform != "linux":
        return True  # these computers have a clock with a battery
    # The kernel stops calling the clock synchronised after some hours without network, though it
    # is still right. The file remains, so a restart then does not stop the logging.
    return SYNCED.exists() or _kernel_state() != TIME_ERROR or _hardware_clock_agrees()


def _kernel_state() -> int:
    # Room for struct timex, which is 208 bytes. All zeros means: only read. A system that refuses
    # even that answers -1. That counts as set, as waiting there would never end.
    return ctypes.CDLL(None).adjtimex(ctypes.create_string_buffer(512))


def _hardware_clock_agrees() -> bool:
    """A clock with a battery needs no network. One that lost its power starts again at a date long
    ago, while the system starts at the last time it remembers, so the two differ."""
    try:
        return abs(int(HARDWARE_CLOCK.read_text()) - time.time()) < 60
    except (OSError, ValueError):
        return False  # there is none, which is normal on a Raspberry Pi 4
