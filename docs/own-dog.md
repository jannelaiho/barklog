# Your own dog or the neighbour's

Out of the box, every dog in earshot counts. barklog can learn the difference from recordings of
both dogs, on your own computer. Nothing is uploaded.

**Expect it to be right about 7 to 8 times in 10,** and better the more you give it.
[Tuning](tuning.md#your-own-dog-or-another) has the numbers. They come from public recordings:
nobody has tried this in a real home yet. It knows only the dogs you gave it. A dog it never heard,
for example on TV, is taken for yours about half the time.

First try to move the microphone away from the wall you share. That may be all you need.

## 1. Record both dogs

Use the microphone that barklog listens with, in its usual place. A phone in another room sounds
different, and barklog could learn that instead of the dog.

This needs saved audio, which is off by default. Clips can include people talking, so read
[privacy](privacy.md) first.

1. Leave `only_own_dog = false`, set `save_clips = true` under `[storage]` in the config file, and
   restart barklog.
2. Wait a few days, until both dogs have barked on several of them.
3. Listen to the clips in `~/.local/share/barklog/clips`. Copy those of your dog into one folder and
   those of the other dogs into another. Leave out the ones with both, or where you aren't sure.
4. Set `save_clips = false` again and restart.

Each folder needs at least 5 recordings and 20 seconds of barking. A few minutes work clearly
better. Keep the file names: they hold the time, and barklog uses it to check itself on other
days than it learned from. If several other dogs live around you, put them all in the second folder.

## 2. Learn

```
barklog learn-dog --mine dogs/mine --others dogs/others
```

It learns from part of the recordings, tries itself on the rest, and says how often it was right:

```
Checked on recordings kept aside while learning:
  your dog: 43 of 47 right
  others:   44 of 56 right
```

If it gets less than two thirds of either side right, it saves nothing. Then more recordings from
more days may help, but some dogs sound too much alike.

## 3. Turn it on

```
[detection]
only_own_dog = true
```

Restart barklog. From then on only your dog counts as barking. Other dogs are still in the log, under
a name of their own, so that you can see when it was wrong:

```
$ barklog today
Barked 1×, 40 s in total, longest 40 s at 16:47, listened for 8 h 41 min. Also heard: another dog once.
  13:20        12 s     2 bursts  peak 0.42  another dog
  16:47        40 s     6 bursts  peak 0.80  barking
```

No message mentions another dog, and with `save_clips` on it gets no clips of its own. It can still be
heard in a clip of your dog, if it barks within about 10 seconds. `barklog analyze` uses the setting too, so
you can try it on a recording first. What was logged before stays as it was.

If both dogs bark within a few seconds, all of it may be logged as one of them. It takes a few seconds
of barking to change its mind. If the second dog is quieter, it is logged even below `threshold`, as long as
there was no pause and it stays above `release`.

## 4. Delete the recordings

barklog doesn't need them any more. Delete your two folders, **and also the originals** in
`~/.local/share/barklog/clips`. They are still there, with the ones you left out, and barklog never deletes
clips. Keep recordings only if you want to add to them later: `learn-dog` starts
from scratch each time. What it learned is in `~/.local/share/barklog/own-dog.json`. To make it forget,
set `only_own_dog = false` and delete that file.

## In Docker

Get the clips out with `docker compose cp barklog:/data/barklog/clips .`, sort them into `dogs/mine`
and `dogs/others`, and run:

```
docker compose run --rm -v "$PWD/dogs:/dogs:ro" barklog learn-dog --mine /dogs/mine --others /dogs/others
```

If it says "Permission denied", run `sudo chown -R 1000 dogs` first: the container runs as user 1000.
Anybody else then needs `sudo` to change or delete that folder. Then set
`only_own_dog = true` in `docker/config/config.toml` and run `docker compose restart`.

Afterwards there are recordings in three places. Delete the folders `clips` and `dogs`, and the originals in
the volume: `docker compose exec barklog rm -r /data/barklog/clips`. What barklog learned is in
`/data/barklog/own-dog.json`, and `rm` in the same way deletes that. These commands have not been
tried yet.
