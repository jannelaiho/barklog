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

The system journal gets starts, stops and problems, but no barks. One exception: a push
that fails is logged, and its time hints at a bark. If you run `barklog run` in a
terminal yourself, it does show them there.

## Only if you turn it on

- **ntfy, webhook, MQTT**: a message with the time and score of a bout, and over MQTT its
  duration. Never audio. This does leave your home if the server is outside it. Topics on the
  public ntfy.sh server can be read by anyone who guesses the name, and a barking dog can hint
  that nobody is home: use a long random topic, or your own server.
- **`--calibrate`**: also stores the time, dog score and most likely sound label (such as
  "Speech" or "Music") of every moment that looked faintly like a dog. Delete it with
  `barklog calibration --clear`.
- **`save_clips`**: saves audio of every bout, from 2 seconds before it, up to about a minute,
  to `~/.local/share/barklog/clips`. That can include people talking. Clips are never deleted
  for you. Recording people without telling them may be illegal where you live.
