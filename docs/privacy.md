# Privacy

## By default

| | |
|---|---|
| Stored | For each bout: start, end, highest score, number of bursts. Also when the logger was listening. |
| Not stored | Audio. About one second of it is held in memory at a time and then overwritten. |
| Sent | Nothing. |
| Fetched | The YAMNet model, once, from Google's servers. Nothing about you is in that request beyond what any download reveals, such as your IP address. |

The log is `~/.local/share/barklog/barklog.db`, readable only by your user. To delete it all:

```
sudo systemctl stop barklog
rm ~/.local/share/barklog/barklog.db*
sudo systemctl start barklog
```

In Docker the log, the model, any clips and what `learn-dog` learned are in a volume. The administrator of the computer can read
it, and so can anyone who may use Docker, and user 1000 while barklog runs, because barklog runs as
that user. That is usually you. Your settings stay in `docker/config`. To delete everything
but them, stop barklog and any open web page, then delete the volume. The last command gives an
error if something still uses it, and then nothing is deleted:

```
docker compose --profile web down --remove-orphans
docker volume rm barklog_log
```

Building the image also fetches programs from Docker Hub, Debian and PyPI, which tells them no more
than any download does.

The system journal, or `docker compose logs` in Docker, gets starts, stops, problems, which other sounds are turned on, and whether other dogs are kept apart. Barks and
other sounds are not logged there, but the time of
a problem can hint at one: for example when a push, a clip or the log itself could not be
written, or when the warning about a silent microphone comes about 30 seconds after the last
sound. If you run `barklog run` in a terminal yourself, it shows them there. In Docker, what a
command shows is also kept in Docker's own log until that command ends, except for the web page.

## Only if you turn it on

- **`[sounds]`**: also stores each howl, ring of the doorbell or breaking glass: which of them, start,
  end, highest score and number of bursts. `barklog web`, the daily digest and every message below
  then include them. A log of the doorbell also shows when you had visitors or a delivery. Speech and
  other sounds that people make are not among the choices, on purpose. After you
  turn a sound off, no message mentions it any more, but what was logged stays in the log, and
  `barklog web` shows it, until you delete the log.
- **`barklog learn-dog`**: reads the recordings in the two folders you name, on this computer, and
  changes nothing in them. It stores `~/.local/share/barklog/own-dog.json`: 522 numbers that say how
  your dog differs from the others, and which sound model they belong to. No sound, times or names,
  and no speech can be made from them. The recordings are yours to delete. Saving them in the first place is `save_clips`, below.
- **`only_own_dog`**: other dogs are stored as "another dog", with the same facts as a bout of barking.
  Without the setting they are stored too, as barking. `barklog web`, `today`, `week` and
  `barklog digest` show them. No push, webhook, MQTT message or daily digest that is sent mentions them. They get no
  clips of their own, but one that barks within about 10 seconds of your dog can be heard in the clip of yours.
- **ntfy, webhook, MQTT**: a message with the kind of sound, the time and the score of a bout, and
  over MQTT its duration. Never audio. This does leave your home if the server is outside it. Topics on the
  public ntfy.sh server can be read by anyone who guesses the name, and a barking dog can hint
  that nobody is home: use a long random topic, or your own server.
- **`digest_at`**: once a day, sends a summary of yesterday to ntfy and the webhook: the date,
  how many times it barked, and when and how long the longest bout was. If barklog missed part of the day,
  also for how long. The webhook also gets how many seconds it barked and listened. For each other sound that is
  turned on and was heard, the digest says how many times, and the webhook also gets for how long. This tells more
  than a single push: a few of them in a row can show when your home is usually empty. Use a topic
  that nobody can guess, or your own server. The log then also stores for which days a digest was
  sent, and whether to ntfy or the webhook. If you delete the log after that time of day, the digest
  for yesterday is sent once more, without data.
- **`barklog web`**: shows the log as a web page: every bout, when barklog was listening, and at
  which hours your dog usually barks. That shows when your home may be empty. Only this computer can
  open it, and only while the command runs. The link holds a random key, new each time, because
  other users of the computer and web pages in your browser could otherwise reach it too. The page
  loads nothing from the internet, and
  the command stores nothing, except that it creates an empty log if there is none. Your browser keeps the link and the days you
  looked at in its history, and sends them along if it syncs that. If you click the link in a
  terminal, other users of the computer may see it for a moment in the list of running programs.
- **The web page in Docker**: closing the terminal does not end it, only Ctrl+C does, or `docker stop`.
  It ends by itself an hour after it was started. Until then the link works, with `--lan` for others on your network too.
- **`barklog web --lan`**: the same page, for other devices on your network too, such as your
  phone. Anyone there who has the link can open it while the command runs, so give it only to people
  you trust. The connection is not encrypted: someone who can listen in on your network, for example
  on public Wi-Fi, can read the page and the key. If a VPN carries all traffic of this computer, the
  page may be offered on the VPN's network instead of your home network.
- **`--calibrate`**: also stores the time, dog score and most likely sound label (such as
  "Speech" or "Music") of every moment that looked faintly like a dog, and one number that says
  which version of the scoring they are from. Delete it with `barklog calibration --clear`.
- **`save_clips`**: saves audio of every bout of barking, from 2 seconds before it, up to about a minute,
  to `~/.local/share/barklog/clips`. That can include people talking. Other sounds save
  nothing by themselves, but most howls count as barking too. Clips are never deleted
  for you. Recording people without telling them may be illegal where you live.
