# Tuning

## Place the microphone first

- Same room as the dog, or with an open door between. Distance costs more than anything else.
- Away from steady noise: fridge, fan, washing machine, open window.
- Not next to the TV, and not against the wall you share with the neighbour's dog.

## Then calibrate for a day

```
sudo systemctl stop barklog      # if it runs as a service
barklog run --calibrate          # leave it running, stop with Ctrl+C
barklog calibration
```

Over SSH, start it inside `tmux`, or it stops when you disconnect. This logs bouts as usual, plus every sound that looked even faintly like a dog. The report
shows how many bouts each threshold would have given, and lists the candidates with their time
and what else they sounded like. Mark the ones you know were your dog, and set
`detection.threshold` between those and the rest.

Calibration data holds labels of other sounds in your home, such as "Speech". Delete it when
you are done: `barklog calibration --clear`. Then `sudo systemctl start barklog`.

## False alarms

| Cause | Try |
|---|---|
| TV dogs | Move the microphone away from the TV. A classifier hears a real dog there. |
| Neighbour's dog | Usually quieter, so it scores lower: raise the threshold. |
| Single clicks, doorbell, dishes | `min_windows = 2`. Very short single barks may then be missed. |
| Talking, radio | `min_windows = 2`, with the same drawback. See [speech and music](#speech-and-music). |
| Crying baby, birds | Raise the threshold to 0.5 or 0.6. |

If `barklog today` shows much less listening time than expected, the microphone may switch itself
off in a quiet room. More than 30 seconds of exact digital silence counts as not listening. Barks
are still caught.

If barks are missed, move the microphone closer before you lower the threshold.

## Measured numbers

### Dogs, noise and other sounds

`tools/evaluate_esc50.py` on ESC-50: all 40 dog clips, and 392 clips of 49 other sounds
(8 each). Each cell counts clips that reach the threshold. The default is 0.4.

| | 0.1 | 0.2 | 0.3 | **0.4** | 0.5 | 0.6 |
|---|---|---|---|---|---|---|
| False alarms, of 392 | 30 | 11 | 4 | **2** | 2 | 1 |
| Dogs found, of 40 | 40 | 40 | 40 | **40** | 40 | 40 |
| 20 dB quieter | 40 | 40 | 40 | **39** | 36 | 36 |
| 40 dB quieter | 38 | 33 | 32 | **30** | 28 | 22 |
| Washing machine, 20 dB below the bark | 40 | 40 | 40 | **40** | 39 | 36 |
| Washing machine, 10 dB below | 39 | 36 | 34 | **32** | 28 | 18 |
| Vacuum cleaner, 20 dB below | 40 | 40 | 40 | **40** | 40 | 35 |
| Vacuum cleaner, 10 dB below | 38 | 38 | 36 | **34** | 30 | 19 |
| Rain, 20 dB below | 40 | 38 | 38 | **38** | 32 | 22 |
| Rain, 10 dB below | 36 | 28 | 27 | **24** | 21 | 9 |
| White noise, 20 dB below | 39 | 39 | 38 | **37** | 35 | 28 |
| White noise, 10 dB below | 36 | 30 | 27 | **22** | 16 | 4 |

The threshold was chosen on these same clips, so treat the numbers as optimistic.

YAMNet also has a "Bark" class. It looks better on clean clips, but in noise it loses out: with
white noise 20 dB below and the same 2 false alarms, "Bark" and its close relatives found 28 of
40 where "Dog" found 37. "Dog" may also react to growling or whining.

### Speech and music

`tools/evaluate_musan.py` on [MUSAN](https://openslr.org/17): 60.4 hours of speech and 42.6 hours
of music, played as recorded. Each cell counts bouts, as the log would show them. There should be
none.

| | 0.1 | 0.2 | 0.3 | **0.4** | 0.5 | 0.6 |
|---|---|---|---|---|---|---|
| Speech, false alarms per hour | 3.97 | 1.22 | 0.84 | **0.55** | 0.31 | 0.10 |
| Speech, in all 60.4 hours | 240 | 74 | 51 | **33** | 19 | 6 |
| Same, with `min_windows = 2` | 28 | 10 | 6 | **2** | 0 | 0 |
| Music, false alarms per hour | 0.26 | 0.09 | 0.07 | **0.07** | 0.05 | 0.05 |
| Music, in all 42.6 hours | 11 | 4 | 3 | **3** | 2 | 2 |
| Same, with `min_windows = 2` | 5 | 2 | 2 | **2** | 1 | 0 |

- The kind of speech matters a lot. At 0.4, 32 of the 33 false alarms came from 40.0 hours of US
  government recordings, and 1 from 20.4 hours of audiobooks.
- Nobody has listened to the false alarms. In spectrograms, the nine that scored highest in speech
  look like short words between pauses, not like dogs. The music ones were not checked, so a real
  dog may be among them.
- What `min_windows = 2` costs in missed barks has not been measured, so the default is still 1.
- The set has no TV sound. Speech and music stand in for it, without the dogs, effects and
  laughter that TV also has. Sound from a TV across the room is also quieter than these recordings.
