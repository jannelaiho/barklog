"""Command line interface."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import signal
import sqlite3
import sys
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from . import __version__
from . import config as configuration
from .capture import CaptureError, audio_file, list_devices, microphone
from .classify import HOP, SAMPLE_RATE, SCORING, Classifier, ModelError, download_model
from .config import Config, ConfigError, Detection
from .daemon import CALIBRATION_FLOOR
from .digest import (
    DigestSender,
    also_heard,
    clock,
    day_bounds,
    digest,
    recording_sentence,
    span,
)
from .events import BARKING, Bout, BoutTracker
from .own_dog import GOOD_ENOUGH, LearningError, OwnDog, check, learn, own_dog_path, require_enough
from .sounds import Trackers, spoken
from .store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="barklog", description="Local-first bark logger.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, help="config file (TOML)")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="listen to the microphone and log barks")
    run.add_argument("--calibrate", action="store_true", help="also log every faint candidate")
    run.add_argument("--save-clips", action="store_true", help="save audio of each bout of barking")
    run.add_argument(
        "--wait-for-clock",
        action="store_true",
        help="listen only once the clock is set (the service does this)",
    )
    commands.add_parser("today", help="today's barking")
    commands.add_parser("week", help="the last 7 days")
    daily = commands.add_parser("digest", help="one sentence about yesterday, or another day")
    daily.add_argument("--day", type=calendar_day, metavar="YYYY-MM-DD", help="another day")
    daily.add_argument("--json", action="store_true", help="the same facts for other programs")
    web = commands.add_parser("web", help="show the log as a web page, until you stop it")
    web.add_argument(
        "--lan",
        action="store_true",
        help="let other devices on your network open it, if they have the link",
    )
    web.add_argument("--port", type=port, default=8765, help="default 8765")
    analyze = commands.add_parser("analyze", help="check a recording, without logging it")
    analyze.add_argument("file", type=Path)
    analyze.add_argument(
        "--started",
        type=time_of_day,
        metavar="HH:MM",
        help="when the recording began, to show clock times",
    )
    calibration = commands.add_parser("calibration", help="report on `run --calibrate` data")
    calibration.add_argument("--clear", action="store_true", help="delete the calibration data")
    learning = commands.add_parser("learn-dog", help="learn to tell your dog from other dogs")
    learning.add_argument(
        "--mine", type=Path, required=True, metavar="FOLDER", help="recordings of your own dog"
    )
    learning.add_argument(
        "--others", type=Path, required=True, metavar="FOLDER", help="recordings of the others"
    )
    commands.add_parser("devices", help="list microphones")
    commands.add_parser("test-notify", help="send a test message to ntfy and the webhook")
    commands.add_parser("download-model", help="fetch the YAMNet model (4 MB)")

    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        # Not every encoding knows "×". A "?" in its place beats no answer at all.
        sys.stdout.reconfigure(errors="replace")
    try:
        config = configuration.load(args.config)
        return COMMANDS[args.command](args, config) or 0
    except (ConfigError, CaptureError, ModelError, RuntimeError, sqlite3.Error) as e:
        print(f"barklog: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def cmd_run(args, config: Config) -> None:
    from .clock import wait_until_set
    from .daemon import floors, listen
    from .notify import Notifier

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("barklog")
    # Show barks live in a terminal, but keep them out of the system journal.
    if sys.stderr.isatty():
        log.setLevel(logging.DEBUG)
    config.storage.save_clips |= args.save_clips
    classify = classifier(config, floors(config, args.calibrate))
    store = Store(config.database)
    store.lock()

    # systemd stops with SIGTERM: leave through the same clean path as Ctrl+C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    notifier = digests = None
    try:
        if args.wait_for_clock:
            wait_until_set()
        notifier = Notifier(config)  # not before: it tells Home Assistant that barklog is online
        threshold = config.detection.threshold
        log.info("listening, threshold %.2f, log in %s", threshold, config.database)
        if config.sounds.chosen:
            log.info("also logging: %s", ", ".join(map(spoken, config.sounds.chosen)))
        if config.detection.only_own_dog:
            log.info("keeping other dogs apart")
        if config.storage.save_clips:
            log.warning("saving audio clips to %s", config.clips_dir)
        if config.notify.digest_at:
            # Before the microphone: a day when it was unplugged is worth hearing about.
            digests = DigestSender(config, notifier)
            digests.start()
        listen(microphone(config.audio.device), classify, config, store, notifier, args.calibrate)
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        if digests:
            digests.close()
        if notifier:
            notifier.close()
        store.close()


def cmd_today(args, config: Config) -> None:
    now = datetime.now().astimezone()
    store = Store(config.database)
    since, until = day_bounds(now)
    bouts, others = store.bouts(since, until), store.other_sounds(since, until)
    print(summary(bouts, others, store.listened(since, until)))
    for bout in in_order(bouts, others):
        print(f"  {clock(bout.start)}  {details(bout, named=bool(others))}")


def cmd_week(args, config: Config) -> None:
    now = datetime.now().astimezone()
    store = Store(config.database)
    for days_ago in range(6, -1, -1):
        since, until = day_bounds(now - timedelta(days=days_ago))
        day = datetime.fromtimestamp(since).strftime("%a %d %b")
        bouts, others = store.bouts(since, until), store.other_sounds(since, until)
        print(f"{day}  {summary(bouts, others, store.listened(since, until))}")


def cmd_digest(args, config: Config) -> None:
    now = datetime.now()
    day = args.day or now.date() - timedelta(days=1)
    if day > now.date():
        raise ConfigError(f"{day} has not happened yet")
    facts = digest(Store(config.database), day, now)
    print(json.dumps(facts) if args.json else facts["text"])


def cmd_web(args, config: Config) -> None:
    from .web import LOCAL, PageServer, lan_address

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    address = lan_address() if args.lan else LOCAL
    with PageServer(config.database, address, args.port, args.lan) as server:
        print(f"Open this link: {server.link}")
        if args.lan:
            print("Anyone on this network who has the link can see when your dog barked, and so")
            print("when you may be out. Nobody can once you stop this.")
            if config.sounds.chosen:
                print("It also shows other sounds, and so perhaps when you had visitors.")
        else:
            print("It works only on this computer. For your phone, use `barklog web --lan`.")
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped. The link no longer works.")


def cmd_analyze(args, config: Config) -> None:
    classify = classifier(config)  # without floors, because it shows the highest score
    trackers = Trackers(config)
    found: list[Bout] = []
    best = length = 0.0
    losses: list[bool] = []
    windows = audio_file(args.file, on_loss=lambda: losses.append(True))
    for window in windows:
        result = classify(window.samples)
        best, length = max(best, result.score), window.end
        changes = trackers.update(window.start, window.end, result.scores, result.own)
        found += [c.bout for c in changes if c.kind == "ended"]
    found += [c.bout for c in trackers.finish()]
    bouts = [b for b in found if b.kind == BARKING]
    others = [b for b in found if b.kind != BARKING]
    # Without a start time, "at 1:02:04" alone would read as a time of day.
    suffix = " into the recording" if args.started is None else ""
    print(
        recording_sentence(
            bouts,
            others,
            lambda start: position(start, args.started) + suffix,
            lost=bool(losses),
        )
    )
    print(
        f"{plural(len(bouts), 'bout')} in {span(length)}, highest score {best:.2f} "
        f"(needs {config.detection.threshold:.2f} in "
        f"{plural(config.detection.min_windows, 'window')} in a row)"
    )
    found = in_order(bouts, others)
    times = [position(bout.start, args.started) for bout in found]
    width = max(map(len, times), default=0)
    for at, bout in zip(times, found, strict=True):
        print(f"  at {at:>{width}}  {details(bout, named=bool(others))}")


def cmd_calibration(args, config: Config) -> None:
    store = Store(config.database)
    if args.clear:
        store.clear_calibration()
        print("Calibration data deleted.")
        return
    rows = store.calibration()
    if not rows:
        print("No calibration data yet. Run `barklog run --calibrate` for a day first.")
        return
    if store.calibration_scoring() != SCORING:
        print(
            "Some or all of this is from another version of barklog, which scored sounds "
            "differently.\nThe numbers below are wrong for this version. Run `barklog calibration "
            "--clear` and calibrate again.\n"
        )
    if config.detection.only_own_dog:
        print("This counts every dog, not only your own.")
    print("Bouts you would have logged at each threshold:")
    for threshold in (CALIBRATION_FLOOR, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        mark = "  <- current" if abs(threshold - config.detection.threshold) < 1e-6 else ""
        print(f"  {threshold:.2f}  {len(replay(rows, config.detection, threshold))}{mark}")
    print("\nCandidates, highest score first. Which of these were really your dog?")
    candidates = sorted(replay(rows, config.detection, CALIBRATION_FLOOR), key=lambda b: -b.peak)
    for bout in candidates[:40]:
        inside = [r for r in rows if bout.start <= r[0] <= bout.end]
        label = max(inside, key=lambda r: r[2])[3]
        when = datetime.fromtimestamp(bout.start).strftime("%a %H:%M:%S")
        print(f"  {when}  {bout.peak:.2f}  {span(bout.duration):>9}  sounded most like: {label}")


def cmd_learn_dog(args, config: Config) -> int:
    if args.mine.resolve() == args.others.resolve():
        raise LearningError("--mine and --others are the same folder")
    download_model()
    classify = Classifier()
    own = barks_in(args.mine, classify, config.detection.threshold)
    others = barks_in(args.others, classify, config.detection.threshold)
    require_enough("your own dog", own)
    require_enough("the other dogs", others)
    right = check(own, others)
    print("Checked on recordings kept aside while learning:")
    print(f"  your dog: {right[0]} of {len(own)} right")
    print(f"  others:   {right[1]} of {len(others)} right")
    if right[0] < GOOD_ENOUGH * len(own) or right[1] < GOOD_ENOUGH * len(others):
        print("That is too close to guessing, so nothing was saved. More recordings may help,")
        print("from more days and from the place where barklog listens.")
        return 1
    model = learn(own, others)
    try:
        model.save(own_dog_path())
    except OSError as e:
        raise LearningError(f"cannot write {own_dog_path()}: {e.strerror}") from e
    print(f"Saved in {own_dog_path()}. It holds numbers, no sound.")
    if not config.detection.only_own_dog:
        print("To use it, set only_own_dog = true under [detection] in the config file.")
    print("If barklog is already running, restart it.")
    return 0


def barks_in(folder: Path, classify: Classifier, threshold: float) -> list[np.ndarray]:
    """The scores of every window with barking, for each recording that has any. In order of
    name, which for saved clips is the order of time."""
    try:
        inside = sorted(p for p in folder.iterdir() if not p.name.startswith("."))
        os.stat(os.path.join(folder, "."))  # some folders can be listed, but nothing in them opened
    except OSError as e:
        raise LearningError(f"cannot read the folder {folder}: {e.strerror}") from e
    # Not Path.is_file(), which raises some errors, and different ones in each Python.
    files = [p for p in inside if os.path.isfile(p)]
    folders = [p for p in inside if os.path.isdir(p)]
    if folders:
        print(f"Leaving out the folders inside {folder}.")
    for path in inside:
        if path not in files and path not in folders:
            print(f"Leaving out {path.name}: not a file, or a link that can't be followed.")
    print(f"Listening to {plural(len(files), 'recording')} in {folder}.", flush=True)
    found = []
    for path in files:
        try:
            rows = [
                classify.scores(window.samples)
                for window in audio_file(path)
                if classify(window.samples).score >= threshold
            ]
        except CaptureError as e:
            print(f"Leaving out {path.name}: {str(e).splitlines()[0]}", flush=True)
            continue
        if rows:
            found.append(np.array(rows))
        else:
            print(f"Leaving out {path.name}: no barking in it.", flush=True)
    return found


def cmd_devices(args, config: Config) -> None:
    print(list_devices())


def cmd_test_notify(args, config: Config) -> int:
    from .notify import Notifier

    results = Notifier(config, mqtt=False).send_test()
    if not results:
        print("Neither notify.ntfy_url nor notify.webhook_url is set.")
        return 1
    for host, ok in results:
        print(f"{host}: {'sent' if ok else 'FAILED'}")
    return 0 if all(ok for _, ok in results) else 1


def cmd_download_model(args, config: Config) -> None:
    print(download_model())


COMMANDS = {
    "run": cmd_run,
    "today": cmd_today,
    "week": cmd_week,
    "digest": cmd_digest,
    "web": cmd_web,
    "analyze": cmd_analyze,
    "calibration": cmd_calibration,
    "learn-dog": cmd_learn_dog,
    "devices": cmd_devices,
    "test-notify": cmd_test_notify,
    "download-model": cmd_download_model,
}


def classifier(config: Config, floors: Mapping[str, float] | None = None) -> Classifier:
    own_dog = OwnDog.load(own_dog_path()) if config.detection.only_own_dog else None
    download_model()
    return Classifier(sounds=config.sounds.chosen, own_dog=own_dog, floors=floors)


def replay(rows, settings: Detection, threshold: float) -> list[Bout]:
    """Run stored calibration scores through the tracker at another threshold."""
    release = min(settings.release, threshold)
    tracker = BoutTracker(Detection(threshold, release, settings.min_windows, settings.merge_gap))
    hop = HOP / SAMPLE_RATE
    changes, previous = [], None
    for start, end, score, _ in rows:
        if previous is not None and start - previous > 1.5 * hop:
            # Scores under the calibration floor are not stored: put one back.
            changes += tracker.update(previous + hop, previous + hop + end - start, 0.0)
        changes += tracker.update(start, end, score)
        previous = start
    changes += tracker.finish()
    return [c.bout for c in changes if c.kind == "ended"]


def in_order(bouts: list[Bout], others: list[Bout]) -> list[Bout]:
    return sorted(bouts + others, key=lambda b: b.start)


def summary(bouts: list[Bout], others: list[Bout], listened: float) -> str:
    if not listened and not bouts and not others:
        return "Not listening, so no data."
    heard = f"listened for {span(listened)}"
    if others:
        heard += f". {also_heard(others).removesuffix('.')}"
    if not bouts:
        return f"{'No barking' if others else 'Quiet'}, {heard}."
    total = sum(b.duration for b in bouts)
    longest = max(bouts, key=lambda b: b.duration)
    return (
        f"Barked {len(bouts)}×, {span(total)} in total, "
        f"longest {span(longest.duration)} at {clock(longest.start)}, {heard}."
    )


def details(bout: Bout, named: bool) -> str:
    """Barks need no name, unless something else is listed with them."""
    text = f"{span(bout.duration):>9}  {plural(bout.bursts, 'burst'):>10}  peak {bout.peak:.2f}"
    return f"{text}  {spoken(bout.kind)}" if named else text


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def time_of_day(text: str) -> int:
    """Seconds since midnight, from a command line argument like 08:30."""
    try:
        t = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a time like 08:30") from None
    return t.hour * 3600 + t.minute * 60


def port(text: str) -> int:
    if not (text.isascii() and text.isdigit() and 1024 <= int(text) <= 65535):
        raise argparse.ArgumentTypeError(f"{text!r} is not a number from 1024 to 65535")
    return int(text)


def calendar_day(text: str) -> date:
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        day = date.min
    if day.year < 2000:
        raise argparse.ArgumentTypeError(f"{text!r} is not a day like 2026-12-24")
    return day


def position(seconds: float, started: int | None) -> str:
    """Where in a recording something is: a clock time if we know when it began, else h:mm:ss."""
    if started is not None:
        minutes = (started + int(seconds)) // 60
        return f"{minutes // 60 % 24:02}:{minutes % 60:02}"
    minutes, rest = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}:{rest:02}"
    return f"{minutes // 60}:{minutes % 60:02}:{rest:02}"


if __name__ == "__main__":
    sys.exit(main())
