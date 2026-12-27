# About this project

- **Goal:** tell people whether, when and for how long their dog barked while they were out,
  without a camera, a cloud or stored audio.
- **First version does:** listen with a microphone, recognise barking on the device, log each
  bout, show today and the week, and send a notification if asked to.
- **Version 1.0 adds:** a daily digest, which is in place, and a month of real use.
- **It leaves out on purpose:** video, recognising speech, accounts and cloud services.
- **We know it works when:** a month of logs from a real home answers the question, and the share
  of false alarms is measured and published.
- **Now most important:** 1. right results on recordings, 2. a real Raspberry Pi and USB
  microphone, 3. a month of real logs, then version 1.0.
- **Devices:** Raspberry Pi 4 or 5 with a USB microphone. The Pi 4 is the weakest one supported.
  Computers with 64-bit Linux or Windows, and Macs with Apple Silicon, are for trying it out.
- **Technology:** Python, Google's YAMNet sound model running on the device, and SQLite. The model
  already knows dogs, so nothing has to be trained. It is meant to run on a Pi, which nobody has
  tried yet.

The order of work is in [issue 20](https://github.com/jannelaiho/barklog/issues/20).

## Decisions

- **Commits:** the author is the owner, with their no-reply GitHub address. No personal address,
  ever, and nothing about AI. Commits from before 2026-12-27 stay as they are.
- **Links:** none to agent sessions, chats or projects, anywhere in this repository.
- **Licence:** MIT.
- **Repository:** public. `main` is protected, with no exceptions.
- **Merging:** agents merge their own pull requests when `scripts/dev/flow merge` allows it.
  Changes to `.github/workflows/` or `scripts/dev/`, and pull requests from outside, need the
  owner's yes.
- **Releases:** the owner approves each one. Version 1.0 waits for a month of real use.
- **Reviews:** one independent review, and two for changes to stored data or privacy. The helper
  checks for one. Getting the second is up to the author.
- **Models:** the strongest for design, hard faults and reviews, a cheaper one for searches and
  simple edits.
- **Backlog:** when out of work, agents take the next issue in the order of issue 20, without asking.
- **Costs:** none without the owner's yes.

## Later decisions

- 2026-12-26: YAMNet's "Dog" score is used and not "Bark", because it finds far more barks in
  background noise at the same number of false alarms. See [tuning](tuning.md).
- 2026-12-26: GitHub can't check for the independent review. It would need a status that only the
  merge helper sets, and agents have no access to set one. So this rule holds only because
  everyone merges with the helper.
- 2026-12-27: these rules follow version 2.2, stage 1, of the owner's
  [agent blueprint](https://github.com/jannelaiho/agent-blueprint), without a copy of it here. To
  take in a newer version, compare it with 2.2 and carry over by hand what is useful. Don't run its
  `apply.sh`: it adds scripts that do the same as `scripts/dev/flow`.
- 2026-12-27: a review stays valid after taking in a newer `main` only if repeating that merge gives
  exactly the same files. Comparing the text of the change without line numbers, as the blueprint
  does in 2.2, misses code moved to a similar place.
- 2026-12-27: a pull request must pass on macOS, Windows and ARM Linux too, because the README names
  them. `scripts/dev/flow merge` checks this, and since the evening also the Docker image on both kinds of
  Linux. macOS and Docker run in pull requests only: `main` gets exactly the files that passed there, and
  on 2026-12-27, 10 of 12 runs on `main` waited five minutes or more for a Mac, three of them in vain. GitHub's own protection of `main` still requires only
  the two x86 Linux checks, until the owner adds the others to it.
- 2026-12-27: a bark needs two windows in a row at a low threshold, each window is scored with and
  without its steady noise, and other animals are left out. It finds more barks in noise with fewer
  false alarms, for up to twice the computing. The numbers and what else was tried are in
  [tuning](tuning.md).
- 2026-12-27: after a power cut the service waits for the right time and does not listen until then.
  Listening at once and correcting the times later would lose no barks, but it means changing saved
  data, and a home without network at boot is rare. barklog waits itself, because systemd's own wait
  is off by default, holds up other programs too and would not say in the log what is wrong.
- 2026-12-27: the daily digest covers yesterday, so it is about a whole day. It is marked as sent
  before sending and tried again only if it certainly did not arrive. In a rare unclear case, such as
  no answer from the server, one gets lost instead of arriving twice.
- 2026-12-27: `barklog analyze` takes the audio from ffmpeg as Matroska, because raw samples carry no
  timestamps and barks after a damaged part got a time that was too early. barklog reads the few
  parts of it that it needs itself, so there is no new dependency. A WAV header is read by barklog
  too: Python's `wave` believes wrong lengths that a recorder leaves when it loses power.
- 2026-12-27: barklog can also log howling, the doorbell and breaking glass, each off by default.
  Whining was planned too, but the model can't tell it from barking, so it is not offered. The
  numbers are in [tuning](tuning.md). Other sounds never count as barks and never turn on the barking
  sensor in Home Assistant. A howl may be logged as both, so that turning a sound on changes nothing
  about the barks. Clips are saved of barking only, because voices follow a doorbell. Speech is not
  a choice and won't be.
- 2026-12-27: the web page runs only while someone runs `barklog web`, is open to the same computer
  alone unless started with `--lan`, and always needs the random key in its link. It is not part of
  the service, because it shows when a home is empty. A page that is always on would need a lasting
  password and encryption, and nobody has asked for one.
- 2026-12-27: the Docker image is built on the user's own computer and not published, because each
  publishing needs the owner's yes and then upkeep. The container may use sound devices and no others, so
  a microphone plugged in later works without full privileges. The web page is a separate command
  that uses the computer's own network, because in the container's network nobody could open it. It ends after an hour,
  because Docker keeps it running when its terminal is closed.
- 2026-12-27: barklog can learn to tell your own dog from others, off by default. It learns on the
  user's own computer from two folders of recordings, because the cloud services for this would get home
  audio. Other dogs are logged as "another dog" and not dropped, so that a wrong guess can be seen. No
  message mentions them. `learn-dog` checks itself on recordings kept aside, and saves nothing if it gets
  less than two thirds of either dog right. It was built before there were recordings from a real home,
  on public ones. The numbers are in [tuning](tuning.md).
- 2026-12-27: an ESP32-S3 board can run the network barklog already uses, so no smaller model is trained
  for it. The trial was on a computer. Firmware waits until somebody has timed the model on a real
  board, because that decides how often it can listen. The numbers are in [esp32](esp32.md).
- 2026-12-27: `barklog run` hears a window a second time only if that can change the log. The barks are
  the same, and it saves most of the computing in a quiet room. `barklog analyze` always hears twice where
  it did before, because it shows the highest score, also when that is too low for a bark.
- 2026-12-27: a window that scores higher as another animal still counts as no bark, although that
  misses barks while a hen or a crow calls. Every gentler rule that was tried let in about one false
  alarm for every four barks it found, and an animal alone is more common than one that calls just
  when the dog barks. Only frogs, insects, a few other animals that sound nothing like a dog, and sounds that are
  no voice left the list, which cost nothing where it was measured. Calibration data now carries the version of the scoring, so that barklog can say when it is
  from before a change like this one. The numbers are in [tuning](tuning.md).
