import json
import socket
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import paho.mqtt.client as mqtt
import pytest

from barklog import notify
from barklog.config import Config
from barklog.events import Bout
from barklog.notify import Notifier

NOW = 1_700_000_000  # Windows has no local time for the first day of 1970


@pytest.fixture
def server():
    received = []
    failures = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, body))
            self.send_response(failures.pop() if failures else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    httpd.received, httpd.failures = received, failures
    yield httpd
    httpd.shutdown()


def config_for(server, **notify_settings):
    config = Config()
    base = f"http://127.0.0.1:{server.server_port}"
    config.notify.ntfy_url = f"{base}/topic"
    config.notify.webhook_url = f"{base}/hook"
    for key, value in notify_settings.items():
        setattr(config.notify, key, value)
    return config


def test_push_and_rate_limit(server):
    notifier = Notifier(config_for(server))
    notifier.started(Bout(NOW, NOW + 1, 0.8))
    notifier.started(Bout(NOW + 100, NOW + 101, 0.8))
    notifier.close()
    (ntfy_path, text), (hook_path, body) = server.received
    assert (ntfy_path, hook_path) == ("/topic", "/hook")
    assert text.startswith(b"Barking started at ")
    assert json.loads(body)["event"] == "bout_started"
    assert set(json.loads(body)) == {"event", "sound", "start", "peak"}


def test_a_push_names_the_sound_and_none_hides_another(server):
    notifier = Notifier(config_for(server))
    for kind in ("barking", "howling", "breaking_glass", "howling"):
        notifier.started(Bout(NOW, NOW + 1, 0.8, kind=kind))
    notifier.close()
    clock = datetime.fromtimestamp(NOW).strftime("%H:%M")
    texts = [body.decode() for path, body in server.received if path == "/topic"]
    assert texts == [
        f"Barking started at {clock}",
        f"Howling started at {clock}",
        f"Breaking glass at {clock}",
    ]
    sounds = [json.loads(body)["sound"] for path, body in server.received if path == "/hook"]
    assert sounds == ["barking", "howling", "breaking_glass"]


def test_the_barking_sensor_ignores_other_sounds(monkeypatch):
    config = Config()
    config.mqtt.host = "broker.invalid"
    sent = []
    monkeypatch.setattr(mqtt.Client, "connect_async", lambda *_: None)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda _: None)
    monkeypatch.setattr(mqtt.Client, "publish", lambda _, *a, **__: sent.append(a))
    notifier = Notifier(config)
    bark, bell = Bout(NOW, NOW + 60, 0.8), Bout(NOW + 5, NOW + 6, 0.8, kind="doorbell")
    notifier.started(bark)
    notifier.started(bell)
    notifier.ended(bell)
    notifier.ended(bark)
    assert [text for topic, text in sent if topic == "barklog/state"] == ["ON", "OFF"]
    events = [json.loads(text) for topic, text in sent if topic == "barklog/event"]
    assert [e["sound"] for e in events] == ["barking", "doorbell", "doorbell", "barking"]


def test_no_rate_limit_when_zero(server):
    notifier = Notifier(config_for(server, min_interval=0, webhook_url=""))
    notifier.started(Bout(NOW, NOW + 1, 0.8))
    notifier.started(Bout(NOW + 100, NOW + 101, 0.8))
    notifier.close()
    assert len(server.received) == 2


def test_retries_after_a_server_error(server, monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0, 0, 0))
    server.failures.append(503)
    assert Notifier(config_for(server, webhook_url="")).send_test()[0][1] is True
    assert len(server.received) == 2


def test_failure_is_logged_without_the_secret_topic(monkeypatch, caplog):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0,))
    config = Config()
    config.notify.ntfy_url = "http://127.0.0.1:9/secret-topic"
    assert Notifier(config).send_test() == [("127.0.0.1", False)]
    assert "could not notify" in caplog.text and "secret-topic" not in caplog.text


def test_silent_by_default():
    notifier = Notifier(Config())
    notifier.started(Bout(NOW, NOW + 1, 0.8))
    assert notifier._worker is None and notifier._mqtt is None


def test_redirect_counts_as_a_failure(server, monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0,))
    server.failures.append(301)
    config = config_for(server, webhook_url="")
    assert Notifier(config).send_test() == [("127.0.0.1", False)]


def test_garbage_response_does_not_stop_later_pushes(monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0,))
    hits = []
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def serve():
            for reply in (b"garbage\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"):
                connection, _ = listener.accept()
                with connection:
                    hits.append(connection.recv(4096))
                    connection.sendall(reply)

        threading.Thread(target=serve, daemon=True).start()
        config = Config()
        config.notify.ntfy_url = f"http://127.0.0.1:{listener.getsockname()[1]}/t"
        config.notify.min_interval = 0
        notifier = Notifier(config)
        notifier.started(Bout(NOW, NOW + 1, 0.8))
        notifier.started(Bout(NOW + 100, NOW + 101, 0.8))
        notifier.close()
    assert len(hits) == 2


def test_test_notify_never_touches_mqtt():
    config = Config()
    config.mqtt.host = "127.0.0.1"
    assert Notifier(config, mqtt=False)._mqtt is None


def test_an_unreachable_mqtt_broker_is_logged_once(monkeypatch, caplog):
    config = Config()
    config.mqtt.host, config.mqtt.password = "broker.invalid", "hunter2"
    monkeypatch.setattr(mqtt.Client, "connect_async", lambda *_: None)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda _: None)
    publisher = notify.MqttPublisher(config.mqtt)
    for _ in range(3):
        publisher._on_connect_fail(None, None)
    assert [r.getMessage() for r in caplog.records].count("MQTT broker broker.invalid:1883 can't be reached; barklog keeps trying") == 1
    assert "hunter2" not in caplog.text
    assert publisher._client.on_connect_fail == publisher._on_connect_fail


def test_devices_says_a_busy_microphone_can_be_missing(monkeypatch):
    import sys
    import types

    sd = types.SimpleNamespace(
        default=types.SimpleNamespace(device=[0, 0]),
        query_devices=lambda: [{"name": "Mic", "max_input_channels": 1}],
    )
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    from barklog.capture import list_devices

    out = list_devices()
    assert "Mic" in out and "in use can be missing" in out
