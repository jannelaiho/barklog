# barklog on an ESP32-S3

An ESP32-S3 is a small Wi-Fi board that costs a fraction of a Raspberry Pi. The idea is that it
listens next to the dog and reports barks, never audio, to a barklog elsewhere in the home.

**There is nothing to install yet.** This page is a trial on a computer. Nobody has run any of it on
a board. The next step needs one: [issue 72](https://github.com/jannelaiho/barklog/issues/72).

## What the trial found

- **No smaller model is needed.** The network inside barklog's own model already uses 8-bit numbers,
  which is what the board is fast at. `tools/esp32_model.py` cuts it out, unchanged.
- **It fits.** It takes 4.0 MB of flash and 243 kB of working memory in TensorFlow Lite for
  Microcontrollers. The chip has 512 kB of its own, and many boards add 8 MB of slower memory.
- **It hears nearly the same.** In 4,320 windows from 432 clips of ESC-50, the score for barking differed
  by at most 0.06, on a scale from 0 to 1. Of the 644 windows in which either heard any barking, 92%
  got exactly the same score. One window ended up on the other side of the threshold.
- **Time is the tight spot.** [Another project](https://github.com/chayuto/ws-ESP32-S3-CAM) ran a
  YAMNet of the same size on a real ESP32-S3. One run took up to 508 ms in 95 of 100 cases, and a note
  in its code says about 650 ms. barklog starts a window every
  490 ms and runs the model once or twice for each.

## Two ways to save time

**Run it a second time only when it matters.** `barklog run` does this everywhere, so a board should too.
The second run is skipped if the voice of another animal scores higher than the dog, or if the first dog score is below
`release` squared, 0.01 by default. The result can't reach `release` then, and the log is the same without
it. It was needed in 0.8% of the windows of speech and fewer than 0.05% of those of music. See
[tuning](tuning.md#how-much-computing-it-takes).

**Listen less often.** `tools/evaluate_esp32.py` on ESC-50 and MUSAN, the sets that
[tuning](tuning.md) describes, at the default threshold of 0.1:

| Seconds between windows | 0.49, as now | **0.73** | 0.97 | 0.49 | 0.73 | 0.97 |
|---|---|---|---|---|---|---|
| Windows in a row that a bark needs | 2 | **2** | 2 | 1 | 1 | 1 |
| Busy running the model, if a run takes 508 ms | 105% | **70%** | 53% | 105% | 70% | 53% |
| Same, if it takes 650 ms | 134% | **90%** | 67% | 134% | 90% | 67% |
| False alarms, of 392 clips | 4.0 | **0.7** | 0.0 | 22.0 | 16.3 | 13.0 |
| Speech, false alarms per hour | 0.10 | **0.04** | 0.00 | 1.54 | 1.06 | 0.83 |
| Music, false alarms per hour | 0.09 | **0.02** | 0.01 | 0.14 | 0.14 | 0.12 |
| Dogs found, of 40 | 40.0 | **37.7** | 35.0 | 40.0 | 40.0 | 40.0 |
| 20 dB quieter | 40.0 | **37.0** | 34.0 | 40.0 | 40.0 | 40.0 |
| 40 dB quieter | 33.0 | **28.7** | 24.5 | 37.0 | 36.3 | 35.2 |
| Washing machine, 10 dB below the bark | 38.5 | **31.7** | 26.8 | 40.0 | 40.0 | 39.5 |
| Vacuum cleaner, 10 dB below | 39.0 | **34.0** | 30.8 | 39.5 | 39.3 | 39.2 |
| Rain, 10 dB below | 34.0 | **29.3** | 24.5 | 38.0 | 37.0 | 36.2 |
| White noise, 10 dB below | 35.0 | **27.3** | 22.2 | 38.5 | 37.7 | 36.8 |

A window every 0.73 s with two in a row is the one to try first. It leaves between a
tenth and a third of the time for everything else. It misses more barks, above all quiet ones and those
in noise, and has fewer false alarms. One window alone finds more
barks, but gives a false alarm about every hour of speech.

- The numbers are averages over the moments at which the first window can start, so they have
  decimals and differ a little from those in [tuning](tuning.md).
- "Busy" already counts the second run only where it matters, during speech. It leaves out turning sound into what the model
  takes in, removing steady noise, and Wi-Fi.
- Espressif's code can also use both cores. How much that helps with this model is not known.
- The comparison of scores used the plain version of the code for such boards, on a computer.
  Espressif's faster version should give the same, but that has not been checked.

## Repeat it

```
.venv/bin/pip install tflite-micro    # Linux only, and optional
.venv/bin/python tools/esp32_model.py yamnet_esp32.tflite ESC-50/audio/*.wav
.venv/bin/python tools/evaluate_esp32.py ESC-50 musan
```

All 2,000 clips take about half an hour in the first tool. The numbers above are from the clips that
`tools/evaluate_esc50.py` uses. The second tool takes about half an hour on four cores.

A ready-made 8-bit YAMNet for these boards
[is on Hugging Face](https://huggingface.co/chayuto/yamnet-mel-int8-tflm). Don't use it as it is: its
page says that it was fitted to random numbers instead of sound, and that this makes it less accurate.
