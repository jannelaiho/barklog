import base64
import hashlib
import http.client
import os
import re
import socket
import threading
import time
from datetime import date, datetime, timedelta

import pytest

from barklog import cli, web
from barklog.config import Config
from barklog.digest import day_bounds
from barklog.events import Bout
from barklog.page import (
    DAYS,
    STYLE,
    HourTotal,
    day_rows,
    day_totals,
    heard_strip,
    hour_totals,
    level,
    page,
)
from barklog.store import Store
from barklog.web import LOCAL, PageServer, WebError, chosen_day, lan_address

DAY = date(2026, 12, 26)  # a Saturday
NOW = datetime(2026, 12, 27, 8, 0)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


@pytest.fixture
def store():
    store = Store(Config().database)
    yield store
    store.close()


@pytest.fixture
def server(store):
    with PageServer(Config().database, LOCAL, 0, lan=False) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def helsinki(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("Windows cannot switch time zone here")
    monkeypatch.setenv("TZ", "Europe/Helsinki")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def at(hour, minute=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute).timestamp()


def listen(store, start, end):
    store.touch_session(store.start_session(start), end)


def get(server, path):
    connection = http.client.HTTPConnection(LOCAL, server.server_port, timeout=10)
    connection.request("GET", path)
    answer = connection.getresponse()
    body = answer.read().decode()
    connection.close()
    return answer, body


def count(html, kind):
    """How many marks of a kind the page has, without those that explain the colours."""
    html = re.sub(r'<ul class="key">.*?</ul>', "", html, flags=re.S)
    return len(re.findall(rf'<i class="{kind}\b', html))


def test_day_rows_split_a_bout_and_a_gap_at_the_hour():
    bout, gap = Bout(at(9, 58), at(10, 3), 0.9), (at(11, 30), at(12, 15))
    listening = [(at(0), gap[0]), (gap[1], day_bounds(DAY)[1])]
    rows = day_rows([bout], listening, DAY, NOW.timestamp())
    assert len(rows) == 24
    parts = {i: [(p.start, p.end) for p, _ in r.bouts] for i, r in enumerate(rows) if r.bouts}
    assert parts == {9: [(at(9, 58), at(10))], 10: [(at(10), at(10, 3))]}
    missing = {i: [part for part, _ in r.gaps] for i, r in enumerate(rows) if r.gaps}
    assert missing == {11: [(at(11, 30), at(12))], 12: [(at(12), at(12, 15))]}


def test_another_sound_is_marked_and_listed_but_is_no_bark(store):
    listen(store, *day_bounds(DAY))
    before = page(store, DAY, NOW, lan=False)
    assert "Another sound" not in before
    store.add_bout(Bout(at(9, 30), at(9, 30) + 5, 0.9, kind="howling"))
    store.add_bout(Bout(at(10), at(10) + 1, 0.9, kind="<b>newer"))
    html = page(store, DAY, NOW, lan=False)
    assert (count(html, "other"), count(html, "bark")) == (2, 0)
    assert "No barking. Also heard: " in html and "howling once" in html
    assert "Howling at 09:30 for 5 s" in html and "<td>Howling, 1 burst</td>" in html
    assert "Another sound" in html and "<b>newer" not in html


def test_a_bark_never_covers_another_sound(store):
    listen(store, *day_bounds(DAY))
    store.add_bout(Bout(at(9, 30), at(9, 30) + 1, 0.9, kind="doorbell"))
    store.add_bout(Bout(at(9, 30) + 3, at(9, 31), 0.9))
    html = page(store, DAY, NOW, lan=False)
    assert html.index('<i class="bark" style="left') < html.index('<i class="other" style="left')


def test_the_rest_of_today_is_neither_quiet_nor_a_gap():
    rows = day_rows([], [(at(0), at(8, 30))], DAY, at(8, 30))
    assert not any(row.gaps for row in rows)
    assert [row.until - row.start for row in rows[7:10]] == [3600, 1800, 0]


def test_a_restart_is_not_a_gap():
    listening = [(at(0), at(10)), (at(10) + 40, day_bounds(DAY)[1])]
    assert not any(row.gaps for row in day_rows([], listening, DAY, NOW.timestamp()))


def test_the_first_minute_of_a_day_without_listening_is_not_called_quiet(store):
    midnight = at(0)
    first, *later = day_rows([], [], DAY, midnight + 30)
    assert [part for part, _ in first.gaps] == [(midnight, midnight + 30)]
    assert not any(row.gaps for row in later)
    assert not any(row.gaps for row in day_rows([], [], DAY, midnight))
    html = page(store, DAY, datetime.fromtimestamp(midnight + 30), lan=False)
    assert "<td>00:00</td><td>30 s</td><td>Not listening</td>" in html


def test_all_views_agree_about_a_bout_longer_than_a_day(store):
    start = at(0) - 2 * 86400
    listen(store, start, at(12))
    store.add_bout(Bout(start, at(12), 0.9))
    html = page(store, DAY, NOW, lan=False)
    assert "Barked once, for 12&nbsp;h 0&nbsp;min at 00:00" in html
    assert "Sat 26 Dec: Barked once, 12 h 0 min in all" in html


def test_the_page_says_what_the_grey_under_a_day_means(store):
    html = page(store, DAY, NOW, lan=False)
    assert "how much of the day barklog was not listening, not when" in html


def test_one_missed_hour_in_a_day_is_wide_enough_to_see():
    assert re.search(r"\.days \.gap\{[^}]*min-width:3px", STYLE)


def test_day_totals_count_a_bout_over_midnight_on_both_days():
    midnight = at(0)
    bouts = [Bout(midnight - 60, midnight + 120, 0.9), Bout(at(9), at(9) + 30, 0.9)]
    totals = day_totals(bouts, [(midnight, at(12))], DAY, NOW.timestamp())
    assert len(totals) == DAYS and totals[-1].day == DAY
    assert [(t.bouts, t.barked, t.listened, t.missed) for t in totals[-2:]] == [
        (1, 60, 0, midnight - day_bounds(DAY - timedelta(days=1))[0]),
        (2, 150, 12 * 3600, 12 * 3600),
    ]


def test_hour_totals_add_up_the_same_weekday():
    before = DAY - timedelta(days=7)
    bouts = [Bout(at(9, 50, d), at(10, 5, d), 0.9) for d in (before, DAY)]
    listening = [(at(9, 0, before), at(10, 30, before)), (at(9), at(10, 30))]
    totals = hour_totals(bouts, listening, DAY, at(10, 45))
    assert totals[5, 9] == HourTotal(barked=1200, listened=7200, missed=2 * 3600)
    # An hour a week, the last one only up to now.
    assert totals[5, 10] == HourTotal(barked=600, listened=3600, missed=2.75 * 3600)
    assert totals[5, 9].minutes_per_hour == 10
    assert sum(t.barked for t in totals.values()) == 1800


def test_a_bark_in_two_minutes_of_listening_is_not_shown_as_constant_barking():
    assert HourTotal(barked=60, listened=120).minutes_per_hour == 1


def test_shades():
    assert [level(m) for m in (0.1, 1, 4.9, 5, 15, 60, 61)] == [1, 2, 2, 3, 4, 4, 4]


@pytest.mark.parametrize(
    ("day", "hours", "third"),
    [(date(2026, 3, 29), 23, "04:00"), (date(2026, 10, 25), 25, "03:00")],
)
def test_days_when_the_clocks_change(helsinki, day, hours, third):
    since, until = day_bounds(day)
    now = until + 3600
    rows = day_rows([], [(since, until)], day, now)
    assert len(rows) == hours and not any(row.gaps for row in rows)
    assert datetime.fromtimestamp(rows[3].start).strftime("%H:%M") == third
    totals = hour_totals([], [(since, until)], day, now)
    heard = [totals[6, hour].listened / 3600 for hour in range(24)]
    assert sum(heard) == hours and heard[3] == (0 if hours == 23 else 2)


def test_page_tells_quiet_barking_and_not_listening_apart(store):
    listen(store, at(8), at(12))
    store.add_bout(Bout(at(9, 12), at(9, 12) + 250, 0.7, 12))
    html = page(store, DAY, NOW, lan=False)
    assert "Barked once, for 4&nbsp;min 10&nbsp;s at 09:12" in html
    assert "<td>09:12</td><td>4 min 10 s</td><td>Barking, 12 bursts</td>" in html
    assert "<td>12:00</td><td>12 h 0 min</td><td>Not listening</td>" in html
    # The day: 1 bout, 20 hours without listening. Below: 1 day and 1 hour with barking, 3 hours
    # quiet, 164 hours and 27 days without listening, and the strip of the one day partly grey.
    assert count(html, "bark") == 1 + 1 + 1
    assert count(html, "gap") == 20 + 28 + 164
    assert count(html, "heard") == 24 + 1 + 3
    assert (
        "Sat 26 Dec: Barked once, 4 min 10 s in all, listened for 4 h 0 min, "
        "not listening for 20 h 0 min" in html
    )
    assert '<i class="gap" style="width:83.3%"></i><i class="heard"></i>' in html
    assert "Sat 09:00 to 10:00: barked 4 min 10 s in 1 h 0 min of listening" in html


@pytest.mark.parametrize(
    ("listened", "missed", "mark"),
    [
        (86400, 0, '<i class="heard"></i>'),
        (86360, 40, '<i class="heard"></i>'),  # a restart
        (28800, 57600, '<i class="gap" style="width:66.7%"></i><i class="heard"></i>'),
        (40, 86360, '<i class="gap" style="width:100%"></i>'),
        (0, 30, '<i class="gap" style="width:100%"></i>'),  # just after midnight
        (30, 0, '<i class="heard"></i>'),
        (0, 86400, '<i class="gap" style="width:100%"></i>'),
    ],
)
def test_a_little_listening_does_not_pass_for_a_whole_day(listened, missed, mark):
    assert heard_strip(listened, missed) == mark


def test_an_hour_of_the_week_needs_half_an_hour_of_listening(store):
    listen(store, at(8, 31), at(9, 30))
    html = page(store, DAY, NOW, lan=False)
    hours = dict(re.findall(r'data-tip="Sat (\d\d):[^"]*"><i class="(\w+)"', html))
    assert (hours["08"], hours["09"], hours["10"]) == ("gap", "heard", "gap")


def test_a_day_label_at_the_right_edge_stays_inside(store):
    monday = datetime(2026, 12, 28, 8)
    assert '<span class="last">28 Dec</span>' in page(store, monday.date(), monday, lan=False)


def test_a_log_that_stopped_long_ago_is_not_called_empty(store):
    listen(store, at(8) - 90 * 86400, at(12) - 90 * 86400)
    assert "Nothing is logged yet" not in page(store, DAY, NOW, lan=False)


def test_an_empty_log_says_how_to_start(store):
    html = page(store, NOW.date(), NOW, lan=False)
    assert "Not listening, so no data." in html and "barklog run" in html
    assert count(html, "bark") == 0 and "Next day" not in html


def test_page_loads_nothing_and_its_script_is_the_allowed_one(server):
    answer, html = get(server, f"/{server.key}/")
    assert answer.status == 200
    assert not re.findall(r"https?://|//\w", html)
    assert set(re.findall(r"(?:src|href)=\"([^?\"]*)", html)) == {"data:,", ""}
    policy = answer.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    script = re.findall(r"<script>(.*?)</script>", html, re.S)[0]
    allowed = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{allowed}'" in policy
    assert answer.headers["Cache-Control"] == "no-store"
    assert answer.headers["Referrer-Policy"] == "no-referrer"


def test_nothing_without_the_key(server, store):
    listen(store, *day_bounds(date.today() - timedelta(days=1)))
    for path in (
        "/",
        "/wrong/",
        f"/{server.key[:-1]}/",
        f"/x/{server.key}/",
        "/?day=2026-12-26",
    ):
        answer, body = get(server, path)
        assert answer.status == 404 and "hour by hour" not in body and server.key not in body


def test_a_malformed_request_gets_the_same_answer(server, caplog):
    with socket.create_connection(server.server_address, timeout=5) as connection:
        connection.sendall(b"GET http://[ HTTP/1.0\r\n\r\n")
        assert b" 404 " in connection.recv(100)
    assert caplog.text == ""


def test_the_link_works_without_its_last_slash(server):
    assert get(server, f"/{server.key}?day=2026-12-26")[0].status == 200


def test_a_browser_that_hangs_up_is_no_error(server, caplog, capfd):
    for error in (ConnectionResetError(), ValueError("real fault")):
        try:
            raise error
        except (ConnectionError, ValueError):
            server.handle_error(None, ("192.168.1.7", 1))
    assert caplog.text.count("could not answer") == 1 and "real fault" in caplog.text
    assert "192.168.1.7" not in caplog.text + "".join(capfd.readouterr())


def test_a_silent_connection_does_not_stay(server, monkeypatch):
    assert web.Handler.timeout == 10
    monkeypatch.setattr(web.Handler, "timeout", 0.05)
    with socket.create_connection(server.server_address, timeout=5) as silent:
        assert silent.recv(1) == b""


def test_a_failed_start_gives_the_place_back(server, monkeypatch, caplog):
    def fail(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as broken:
        broken.setattr(threading.Thread, "start", fail)
        for _ in range(server.MOST_AT_ONCE + 1):
            with socket.create_connection(server.server_address, timeout=5) as connection:
                assert connection.recv(1) == b""
    assert get(server, f"/{server.key}/")[0].status == 200


def test_ctrl_c_just_after_a_connection_starts_gives_its_place_back_once(server, monkeypatch):
    start = threading.Thread.start

    def interrupted(self):
        start(self)
        raise KeyboardInterrupt

    ours, theirs = socket.socketpair()
    with ours, monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", interrupted)
        with pytest.raises(KeyboardInterrupt):
            server.process_request(theirs, ("127.0.0.1", 1))
        assert server._free._value == server.MOST_AT_ONCE - 1  # the thread still answers
    deadline = time.monotonic() + 5
    while server._free._value < server.MOST_AT_ONCE and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server._free._value == server.MOST_AT_ONCE


def test_no_other_program_can_take_the_port_on_windows():
    # Elsewhere it lets barklog start again at once. Only the check on Windows can tell.
    assert PageServer.allow_reuse_address == (os.name == "posix")


def test_too_many_connections_are_turned_away(server, caplog):
    held = [socket.create_connection(server.server_address) for _ in range(server.MOST_AT_ONCE)]
    for _ in range(2):
        with socket.create_connection(server.server_address, timeout=5) as one_more:
            assert one_more.recv(1) == b""
    assert caplog.text.count("too many connections") == 1
    server._said_full -= 60  # a minute later
    with socket.create_connection(server.server_address, timeout=5) as one_more:
        assert one_more.recv(1) == b""
    assert caplog.text.count("too many connections") == 2
    for connection in held:
        connection.close()
    deadline = time.monotonic() + 5
    while server._free._value < server.MOST_AT_ONCE and time.monotonic() < deadline:
        time.sleep(0.01)
    assert get(server, f"/{server.key}/")[0].status == 200


def test_the_key_is_new_each_time(server):
    with PageServer(Config().database, LOCAL, 0, lan=False) as other:
        assert other.key != server.key
    assert re.fullmatch(r"\w{4}-\w{4}-\w{4}", server.key)


def test_only_this_computer_unless_asked(server):
    assert server.server_address[0] == "127.0.0.1"
    assert server.link == f"http://127.0.0.1:{server.server_port}/{server.key}/"


@pytest.mark.parametrize(("flags", "address"), [([], "127.0.0.1"), (["--lan"], "192.168.1.5")])
def test_command_prints_the_link(monkeypatch, capsys, flags, address):
    seen = []

    class Fake(PageServer):
        def __init__(self, database, address, port, lan):
            seen.append((address, port, lan))
            super().__init__(database, LOCAL, 0, lan)

        def serve_forever(self, poll_interval=0.5):
            raise KeyboardInterrupt

    monkeypatch.setattr(web, "PageServer", Fake)
    monkeypatch.setattr(web, "lan_address", lambda: "192.168.1.5")
    assert cli.main(["web", *flags]) == 0
    out = capsys.readouterr().out
    assert seen == [(address, 8765, bool(flags))]
    assert "Open this link: http://127.0.0.1:" in out and "no longer works" in out
    assert ("Anyone on this network" in out) == bool(flags)


@pytest.mark.parametrize("address", ["8.8.8.8", "100.64.0.9", None])
def test_lan_refuses_a_public_address_and_no_network(monkeypatch, address):
    class Probe(socket.socket):
        def connect(self, _):
            if address is None:
                raise OSError("Network is unreachable")

        def getsockname(self):
            return (address, 1)

    monkeypatch.setattr(web.socket, "socket", Probe)
    with pytest.raises(WebError, match="not safe" if address else "not on a network"):
        lan_address()


def test_a_port_in_use_is_explained(server, capsys, monkeypatch):
    # Should the port be free after all, fail instead of serving forever.
    monkeypatch.setattr(PageServer, "serve_forever", lambda self: None)
    assert cli.main(["web", "--port", str(server.server_port)]) == 1
    assert "try another --port" in capsys.readouterr().err


def test_an_unreadable_log_is_reported_in_both_places(server, caplog, home):
    server.database = home / "bad.db"
    server.database.write_bytes(b"not a database, but long enough to look at" * 50)
    answer, body = get(server, f"/{server.key}/")
    assert answer.status == 500 and "read" in body
    assert "could not read the log" in caplog.text and server.key not in caplog.text


def test_requests_are_not_logged(server, capfd, caplog):
    get(server, f"/{server.key}/?day=2026-12-26")
    out, err = capfd.readouterr()
    assert (out, err, caplog.text) == ("", "", "")


@pytest.mark.parametrize(
    ("query", "day"),
    [
        ("", NOW.date()),
        ("day=2026-12-26", DAY),
        ("day=2026-12-28", None),
        ("day=0001-01-01", None),
        ("day=<script>", None),
    ],
)
def test_chosen_day(query, day):
    assert chosen_day(query, NOW.date()) == day
