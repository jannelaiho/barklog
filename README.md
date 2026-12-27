# barklog

I wanted to know if my dog barks when I'm out. Every product wanted to sell me a cloud
camera. So: a microphone, a classifier that runs on-device, and a log. No video, no cloud,
no audio ever leaves the flat. Only timestamps.

```
$ barklog today
Barked 3×, 4 min 52 s in total, longest 4 min 10 s at 13:20, listened for 8 h 41 min.
  09:12         2 s     1 burst  peak 0.71
  13:20  4 min 10 s   38 bursts  peak 0.93
  16:47        40 s    6 bursts  peak 0.80
```

(Example output. It also says when it was *not* listening, so a quiet day and
a dead microphone look different.)

**Status: early.** The code works end to end on recorded barks played through a simulated
microphone on Linux. Every change is also tested on ARM Linux, macOS and Windows,
on computers without a microphone. It has not yet run on a real Raspberry Pi, with a real
microphone, or in a real flat.

## Try it without buying anything

You need Python 3.11+ on 64-bit Linux, an Apple Silicon Mac or Windows. Reading anything but
16 kHz mono WAV also needs `ffmpeg`. On Linux, install `libportaudio2` too.

```
python3 -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install .
barklog analyze recording.m4a    # a phone recording of your dog
barklog run                      # listen with the built-in microphone
```

No microphone set up? Leave a phone recording at home and check the file later. It can be a whole
day long. Say when you started it and you get clock times:

```
barklog analyze recording.m4a --started 08:30
```

The first line sums it up: "Barked 3×, longest 4 min at 13:20, quiet otherwise." It is only about
the recording, not the rest of the day. If part of the file is known to be lost, it says so, and
whether the times after that part can still be trusted. Some files don't say how long they should
be, for example many AAC and some MP3 files. Then a missing end can't be noticed, so check that the
length on the second line is right. For most such files a warning reminds you. Every bout follows below it. Without `--started`, times
count from the start of the recording.

On a Mac, allow the terminal to use the microphone when asked, and use
`caffeinate -i barklog run` to keep it awake with the lid open.

## Raspberry Pi

- Raspberry Pi 4 or 5 with 64-bit Raspberry Pi OS (Bookworm or later)
- a USB microphone that records at 16, 32 or 48 kHz (most do)
- a network connection at boot: a Pi forgets the time without power, except a Pi 5 with a clock
  battery. After a power cut the service listens only once it has fetched the time, so that no bark
  gets a wrong one. Until then `journalctl -u barklog` says that it is waiting

```
git clone https://github.com/jannelaiho/barklog && cd barklog
./install.sh
barklog devices                          # find your microphone
nano ~/.config/barklog/config.toml       # set audio.device
sudo systemctl restart barklog
journalctl -u barklog                    # any problems?
barklog today                            # bark, wait 10 s, look
```

`install.sh` sets up a service that starts at boot and restarts by itself, for example after
the microphone was unplugged. If `barklog` is not found, log out and in again.

If the Pi can't fetch the time, because there is no network or it blocks time servers (NTP), and it
has no clock battery either, barklog keeps waiting, even if you set the clock by hand. To turn the
wait off, run `sudo systemctl edit barklog`, add this with your own user name, and restart it.
After a power cut you then have to set the clock before you can trust the times.

```
[Service]
ExecStart=
ExecStart=/home/you/.local/share/barklog/venv/bin/barklog run
```

## Docker

For a computer that already runs Docker, with 64-bit Linux on a PC or a Raspberry Pi 4 or 5. Docker on
Windows and macOS can't reach the microphone, so there use the steps under "Try it". You need Docker
Compose too.

```
git clone https://github.com/jannelaiho/barklog && cd barklog
docker compose build                        # builds the image on this computer
docker compose run --rm barklog devices     # find your microphone
install -m 600 config.example.toml docker/config/config.toml
nano docker/config/config.toml              # set audio.device
docker compose up -d --build                # listen
docker compose logs -t                      # any problems?
docker compose run --rm barklog today       # bark, wait 10 s, look
```

If the microphone is the only one and the system's default, `docker compose up -d --build` alone is
enough. It starts again after the microphone was unplugged, and at boot if Docker does. To update, run `git pull` and
`docker compose up -d --build`. The log and the settings stay. After a change of settings, run
`docker compose restart`.

`today`, `week`, `digest`, `calibration` and `test-notify` all work like `today` above. These differ:

- **`devices`** can leave out a microphone that is in use. Run `docker compose stop` first, and
  `docker compose start` afterwards.
- **`web`** is `docker compose run --rm web`, with `--lan` at the end to open it on your phone. Stop it with
  Ctrl+C. If you close the terminal instead, the page stays open until an hour after the start, when
  it always ends. To end it sooner, find its name with `docker ps` and run `docker stop` with it.
- **`analyze`** has to be given the file, and it must be 16 kHz mono WAV, because ffmpeg would make the
  image much bigger:
  `docker compose run --rm -v "$PWD/dog.wav:/dog.wav:ro" barklog analyze /dog.wav`

Good to know:

- The container may use the sound devices and the network, but no other devices, no files outside its own
  folders and no administrator rights. The web page shares the network of the computer itself.
- barklog runs as user 1000. If `id -u` shows another number, run
  `sudo chown 1000 docker/config/config.toml`, or it can't read your settings.
- "Permission denied" about a sound device, or no microphones in the list though one is plugged in?
  Your system may have another number for the group `audio` than 29. Put `AUDIO_GID=` and the number that
  `getent group audio` shows in a file named `.env`, and run `docker compose up -d --build` again.
- For an MQTT broker or webhook on the same computer, set its address on your network. `localhost`
  would be the container itself.
- Leave `database` and `clips_dir` empty. To get saved clips out, run
  `docker compose cp barklog:/data/barklog/clips .`
- It uses the time zone of the computer and waits for the right time like the service does. But if a
  Pi has been without network for many hours and barklog then restarts, it waits until the network is back.

This was tried with a pretend microphone only.

## Commands

| | |
|---|---|
| `barklog today`, `barklog week` | what happened |
| `barklog digest` | yesterday in one sentence, `--day 2026-12-24` for another day, `--json` for other programs |
| `barklog web` | the log as a web page, `--lan` to open it on your phone |
| `barklog run` | listen (the service does this) |
| `barklog analyze FILE` | check a recording without logging it, `--started 08:30` for clock times |
| `barklog run --calibrate`, then `barklog calibration` | pick a threshold from your own data |
| `barklog learn-dog` | [learn](docs/own-dog.md) to tell your dog from other dogs |
| `barklog devices` | list microphones |
| `barklog test-notify` | try out ntfy and the webhook |

## Web page

![The page: a day hour by hour, barks per day, and barks by weekday and hour](docs/web-page.png)

(Made-up data.) `barklog web` prints a link to a page with three views: the day hour by hour, how many times your
dog barked on each of the last 28 days, and at which hours it usually barks. Hours when barklog was
not listening are grey, so they don't look like quiet ones. A day with only some listening has
a partly grey strip under it. An hour of the week without barks is grey until barklog has listened to
half an hour of it.

Only the same computer can open it. On a Pi without a screen, or to see it on your phone, run
`barklog web --lan`. Then any device on your network can open the page, but only with the link,
which has a random key in it. Think about who you give it to: the page shows when your home may be
empty. The connection is not encrypted, so don't use `--lan` on a network you don't trust. It works until you press Ctrl+C, and the next time the key is a new one.

## Other sounds

barklog can also log howling, the doorbell and breaking glass. All three are off until you turn
them on in the [config file](config.example.toml):

```
[sounds]
howling = true
```

They then show up by name, and never count as barks:

```
$ barklog today
Barked 1×, 40 s in total, longest 40 s at 16:47, listened for 8 h 41 min. Also heard: howling once.
  13:20        12 s     2 bursts  peak 0.42  howling
  16:47        40 s     6 bursts  peak 0.80  barking
```

A howl is nearly always logged as barking too. On public recordings barklog found 24 of 32 howls, but
only 50 of 144 doorbells and about half of the breaking glass, so **don't use it as an alarm**. False
alarms were rare: none for howling and breaking glass in 103 hours of speech and music, and two for
the doorbell. [Tuning](docs/tuning.md#other-sounds) has all the numbers. To find out if it knows
your doorbell, turn that on, record the bell with your phone and run `barklog analyze` on it.

If you go back to a barklog from before this, it counts the other sounds in the log as barks.

Whining is not on the list, because the model can't tell it from barking. Much of it is logged as
barking. barklog has no setting for speech, and won't get one.

## Notifications

All off until you set them in the [config file](config.example.toml).

- **ntfy** and **webhook**: a push when a bout starts, at most one per 15 minutes for each kind of
  sound.
- **Daily digest**: set `digest_at = "08:00"` to also get yesterday in one sentence, by ntfy and
  webhook: "Sat 26 Dec: Barked 3×, longest 4 min 10 s at 13:20, quiet otherwise." If barklog was
  not listening for part of the day, it says for how long. If the server can't be
  reached or refuses the message, it is tried again until midnight. If it is unclear whether the
  message arrived, it is not sent again, so that you never get it twice.
- **MQTT**: each bout, while the broker is reachable, as JSON on `barklog/event`, and barking also as ON/OFF on `barklog/state`. Home
  Assistant finds the sensor by itself. Install with `pip install '.[mqtt]'`; `install.sh`
  already includes it.

## How it works

Audio is cut into 1-second windows that overlap by half. [YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet),
Google's pretrained sound model, scores each one for 521 kinds of sound, once as it is
and, if it may be a bark, once more with steady noise taken out. Two windows in a row that sound like a dog, and not more like
another animal, are a bark. Barks less than 10 seconds apart are one bout. Bouts go to SQLite.

Start times and durations are accurate to about a second. "Bursts" counts separate barks or
unbroken runs of them, not every single woof.

## How accurate is it?

On [ESC-50](https://github.com/karolpiczak/ESC-50), with default settings, it found **40 of 40**
dog clips and raised **3 false alarms in 392** other clips (a pig, a rooster
and a creaking door).

Background noise is the weak spot. With rain 10 dB below the bark it found 33 of 40. The full
table is in [docs/tuning.md](docs/tuning.md).

On [MUSAN](https://openslr.org/17), 103 hours of speech and music but no TV sound, it raised about
**one false alarm per 9 hours of speech** and **one per 14 hours of music**.

These are recordings, not a real home, so expect a real one to be harder. Real numbers will
follow after a month of use.

## Good to know

- Where the microphone stands matters more than any setting. See [tuning](docs/tuning.md).
- It counts every dog, also one on TV. It can [learn to tell yours from the neighbour's](docs/own-dog.md)
  from recordings of both. On public recordings that was right about 7 to 8 times in 10.
- What is stored and sent: [docs/privacy.md](docs/privacy.md).

## Development

```
scripts/dev/setup    # installs into .venv
scripts/dev/check    # format, lint, types, tests, build
```

MIT licence. The YAMNet model is downloaded from Google on first use and is not part of this
repository.
