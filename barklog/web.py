"""Serves the page of `barklog web`, only for as long as the command runs."""

from __future__ import annotations

import ipaddress
import logging
import math
import os
import secrets
import socket
import socketserver
import sqlite3
import sys
import threading
import time
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .page import CONTENT_POLICY, message, page
from .store import Store, StoreError

log = logging.getLogger(__name__)

LOCAL = "127.0.0.1"
# No 0/o, 1/l/i or similar: people type this on a phone.
KEY_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"


class WebError(RuntimeError):
    pass


def new_key() -> str:
    """About 59 random bits: easy enough to type, and far too many to guess over a network."""
    return "-".join("".join(secrets.choice(KEY_LETTERS) for _ in range(4)) for _ in range(3))


def lan_address() -> str:
    """This computer's address on the home network. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            # Connecting a UDP socket only picks a route. The address is reserved for examples.
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError as e:
            raise WebError("this computer is not on a network") from e
    if not ipaddress.ip_address(address).is_private:
        raise WebError("this computer's address is not a home network one, so --lan is not safe")
    return address


class PageServer(ThreadingHTTPServer):
    MOST_AT_ONCE = 32  # connections, or any device on the network could use up this computer
    daemon_threads = True
    # On Windows this option would let another program take over the same port.
    allow_reuse_address = os.name == "posix"

    def __init__(self, database: Path, address: str, port: int, lan: bool):
        self.database = database
        self.lan = lan
        # Also needed on this computer alone: other users of it can reach the port, and so can
        # a web page that points its own name at this address.
        self.key = new_key()
        self._free = threading.BoundedSemaphore(self.MOST_AT_ONCE)
        self._said_full = -math.inf
        try:
            super().__init__((address, port), Handler)
        except OSError as e:
            raise WebError(f"cannot use port {port}, try another --port: {e.strerror}") from e

    def server_bind(self) -> None:
        # The usual one also looks up this computer's name, which asks a name server.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]  # type: ignore[assignment]

    @property
    def link(self) -> str:
        return f"http://{self.server_name}:{self.server_port}/{self.key}/"

    def process_request(self, request, client_address) -> None:
        if self._free.acquire(blocking=False):
            try:
                super().process_request(request, client_address)
            except Exception:  # no thread was started, so nothing else gives the place back
                # Not for Ctrl+C: it can come after the start, and then the thread does that.
                self._free.release()
                raise
            return
        # At most once a minute, or a flood of connections would flood the terminal too.
        if time.monotonic() - self._said_full >= 60:
            self._said_full = time.monotonic()
            log.warning("too many connections at once, turning some away")
        self.shutdown_request(request)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()

    def handle_error(self, request, client_address) -> None:
        # The usual one prints who connected. A browser that hangs up early is no problem.
        if not isinstance(sys.exception(), ConnectionError):
            log.exception("could not answer a request")


class Handler(BaseHTTPRequestHandler):
    server: PageServer
    timeout = 10  # seconds a silent connection may stay open
    server_version = "barklog"
    sys_version = ""

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        # People type the link, so it also works without the last slash.
        asked = path.removesuffix("/").encode()
        if not secrets.compare_digest(asked, f"/{self.server.key}".encode()):
            self._reply(404, message("Nothing here. Check that you have the whole link."))
            return
        now = datetime.now()
        day = chosen_day(query, now.date())
        if day is None:
            self._reply(404, message("There is no such day in the log."))
            return
        try:
            store = Store(self.server.database)  # its own: a connection belongs to one thread
            try:
                body = page(store, day, now, self.server.lan)
            finally:
                store.close()
        except (sqlite3.Error, StoreError, OSError) as e:
            log.error("could not read the log: %s", e)
            self._reply(500, message("The log can't be read. The terminal says why."))
            return
        self._reply(200, body)

    def _reply(self, status: int, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CONTENT_POLICY)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args) -> None:
        """Nothing: it would write the key, and who looked when, to the terminal."""


def chosen_day(query: str, today: date) -> date | None:
    """The day asked for, today if none, or None if that can't be shown."""
    asked = parse_qs(query).get("day")
    if not asked:
        return today
    try:
        day = datetime.strptime(asked[0], "%Y-%m-%d").date()
    except ValueError:
        return None
    return day if date(2000, 1, 1) <= day <= today else None
