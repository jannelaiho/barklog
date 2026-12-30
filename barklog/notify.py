"""Optional outputs: ntfy, webhook and MQTT. All off unless configured.

Only the kind of sound, times, durations and scores are ever sent. Audio never reaches this module.
"""

from __future__ import annotations

import http.client
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit

from .config import Config, Mqtt
from .events import BARKING, Bout
from .sounds import SOUNDS, spoken

log = logging.getLogger(__name__)

RETRY_DELAYS = (0, 5, 30)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would follow by turning the POST into an empty GET: better to fail."""

    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def payload(event: str, bout: Bout) -> dict:
    data = {
        "event": event,
        "sound": bout.kind,
        "start": iso(bout.start),
        "peak": round(bout.peak, 3),
    }
    if event == "bout_ended":
        data |= {
            "end": iso(bout.end),
            "duration_s": round(bout.duration, 1),
            "bursts": bout.bursts,
        }
    return data


def push_text(data: dict) -> str:
    sound, clock = data["sound"], datetime.fromisoformat(data["start"]).strftime("%H:%M")
    started = "" if sound in SOUNDS and SOUNDS[sound].moment else " started"
    return f"{spoken(sound).capitalize()}{started} at {clock}"


def iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


class Notifier:
    """Sends from a background thread, so a slow network never delays listening."""

    def __init__(self, config: Config, mqtt: bool = True):
        self.config = config.notify
        self._last_push: dict[str, float] = {}
        self._queue: queue.Queue = queue.Queue(maxsize=100)
        self._mqtt = MqttPublisher(config.mqtt) if mqtt and config.mqtt.host else None
        self._worker = None
        if self.config.ntfy_url or self.config.webhook_url:
            self._worker = threading.Thread(target=self._send_all, daemon=True)
            self._worker.start()

    def started(self, bout: Bout) -> None:
        if self._mqtt:
            self._mqtt.publish("bout_started", bout)
        if not self._worker:
            return
        now = time.monotonic()
        # Each sound on its own, or a bark would hide the breaking glass after it.
        last = self._last_push.get(bout.kind)
        if last is not None and now - last < self.config.min_interval:
            return
        self._last_push[bout.kind] = now
        try:
            self._queue.put_nowait(payload("bout_started", bout))
        except queue.Full:
            log.error("notification queue is full, dropping one")

    def ended(self, bout: Bout) -> None:
        if self._mqtt:
            self._mqtt.publish("bout_ended", bout)

    def close(self) -> None:
        if self._worker:
            self._queue.put(None)
            self._worker.join(timeout=10)
        if self._mqtt:
            self._mqtt.close()

    def _send_all(self) -> None:
        while (data := self._queue.get()) is not None:
            for request in self.requests(data):
                self._send(request)

    @property
    def targets(self) -> list[str]:
        urls = {"ntfy": self.config.ntfy_url, "webhook": self.config.webhook_url}
        return [name for name, url in urls.items() if url]

    def requests(self, data: dict) -> list[urllib.request.Request]:
        return [self.request(target, data) for target in self.targets]

    def request(self, target: str, data: dict) -> urllib.request.Request:
        if target == "ntfy":
            text = data["text"] if data["event"] == "digest" else push_text(data)
            return urllib.request.Request(
                self.config.ntfy_url,
                data=text.encode(),
                headers={"Title": "Bark logger", "Tags": "dog"},
            )
        return urllib.request.Request(
            self.config.webhook_url,
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "barklog"},
        )

    def _send(self, request: urllib.request.Request) -> bool:
        error = None
        for delay in RETRY_DELAYS:
            time.sleep(delay)
            try:
                with _opener.open(request, timeout=10):
                    return True
            except (OSError, ValueError, http.client.HTTPException) as e:
                error = e
        # The URL may hold a secret topic or token, so only the host is logged.
        log.error("could not notify %s: %s", _host(request), error)
        return False

    def send_once(self, target: str, data: dict) -> bool:
        """One attempt. False only if the message certainly did not arrive, so that trying
        again cannot deliver it twice."""
        request = self.request(target, data)
        error: Exception
        try:
            with _opener.open(request, timeout=10):
                return True
        except urllib.error.HTTPError as e:
            # A redirect is unclear: some servers do the work first and then answer with one.
            error, refused = e, 400 <= e.code < 500 or e.code == 503
        except urllib.error.URLError as e:  # urllib's word for: no connection
            error, refused = e, True
        except (OSError, ValueError, http.client.HTTPException) as e:
            error, refused = e, False
        ending = "will try again" if refused else "it may have arrived, so not trying again"
        log.error("could not send the digest to %s: %s (%s)", _host(request), error, ending)
        return not refused

    def send_test(self) -> list[tuple[str, bool]]:
        now = time.time()
        data = payload("test", Bout(now, now, 0.0))
        return [(_host(r), self._send(r)) for r in self.requests(data)]


def _host(request: urllib.request.Request) -> str:
    return urlsplit(request.full_url).hostname or "?"


class MqttPublisher:
    """Publishes <topic>/event (JSON), <topic>/state (ON during barking) and <topic>/status."""

    def __init__(self, config: Mqtt):
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            raise RuntimeError("MQTT needs an extra package: pip install 'barklog[mqtt]'") from None
        self.config = config
        self._state = "OFF"
        self._unreachable = False
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if config.username:
            self._client.username_pw_set(config.username, config.password)
        self._client.will_set(f"{config.topic}/status", "offline", retain=True)
        self._client.on_connect = self._on_connect
        self._client.on_connect_fail = self._on_connect_fail
        self._client.connect_async(config.host, config.port)
        self._client.loop_start()  # reconnects by itself

    def _on_connect_fail(self, client, userdata) -> None:
        if not self._unreachable:  # paho retries every few seconds: say it once
            self._unreachable = True
            log.error(
                "MQTT broker %s:%s can't be reached; barklog keeps trying",
                self.config.host,
                self.config.port,
            )

    def _on_connect(self, client, userdata, flags, reason, properties) -> None:
        self._unreachable = False
        if reason.is_failure:
            log.error("MQTT broker refused the connection: %s", reason)
            return
        topic = self.config.topic
        client.publish(f"{topic}/status", "online", retain=True)
        client.publish(f"{topic}/state", self._state, retain=True)
        if self.config.ha_discovery:
            unique = topic.replace("/", "_")
            sensor = {
                "name": "Barking",
                "unique_id": f"{unique}_barking",
                "device_class": "sound",
                "state_topic": f"{topic}/state",
                "availability_topic": f"{topic}/status",
                "device": {"identifiers": [unique], "name": "Bark logger"},
            }
            client.publish(
                f"homeassistant/binary_sensor/{unique}/config", json.dumps(sensor), retain=True
            )

    def publish(self, event: str, bout: Bout) -> None:
        topic = self.config.topic
        if bout.kind == BARKING:
            self._state = "ON" if event == "bout_started" else "OFF"
            self._client.publish(f"{topic}/state", self._state, retain=True)
        self._client.publish(f"{topic}/event", json.dumps(payload(event, bout)))

    def close(self) -> None:
        try:
            info = self._client.publish(f"{self.config.topic}/status", "offline", retain=True)
            info.wait_for_publish(timeout=2)
        except (RuntimeError, ValueError):
            pass  # not connected: the broker sends the will instead
        self._client.disconnect()
        self._client.loop_stop()
