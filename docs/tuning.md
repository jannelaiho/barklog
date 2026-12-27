# Tuning

## Place the microphone first

- Same room as the dog, or with an open door between. Distance costs more than anything else.
- Away from steady noise: fridge, fan, washing machine, open window.
- Not next to the TV, and not against the wall you share with the neighbour's dog.

## Then calibrate for a day

Some changes to barklog give the same sound another score: hearing every window twice was one, and
no longer taking frogs and insects for other animals is another. Data from before such a change gives
wrong counts. `barklog calibration` and `barklog run --calibrate` say so when what is stored is that
old. Then run `barklog calibration --clear` first.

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
| Neighbour's dog | Usually quieter, so it scores lower: raise the threshold. If that is not enough, barklog can [learn the difference](own-dog.md). |
| Talking, radio, creaking doors | Raise the threshold to 0.15 or 0.2. |
| Other animals | Same. Sounds that score higher as another animal are left out already. |

If `barklog today` shows much less listening time than expected, the microphone may switch itself
off in a quiet room. More than 30 seconds of exact digital silence counts as not listening. Barks
are still caught.

If barks are missed, move the microphone closer before you lower the threshold.

## Measured numbers

### Dogs, noise and other sounds

`tools/evaluate_esc50.py` on ESC-50: all 40 dog clips, and 392 clips of 49 other sounds
(8 each). Each cell counts clips in which barklog logs a bout. The default is 0.1. "Before" is what
barklog did at first, on the same clips: one hearing, one window, threshold 0.4.

| | 0.05 | **0.1** | 0.15 | 0.2 | 0.3 | 0.4 | Before | Any animal |
|---|---|---|---|---|---|---|---|---|
| False alarms, of 392 | 9 | **3** | 1 | 1 | 1 | 0 | 4 | 6 |
| Dogs found, of 40 | 40 | **40** | 40 | 40 | 40 | 40 | 40 | 40 |
| 20 dB quieter | 40 | **40** | 40 | 39 | 39 | 36 | 39 | 40 |
| 40 dB quieter | 37 | **33** | 30 | 29 | 24 | 22 | 30 | 33 |
| Washing machine, 20 dB below the bark | 40 | **40** | 40 | 40 | 38 | 37 | 39 | 40 |
| Washing machine, 10 dB below | 40 | **38** | 36 | 35 | 30 | 27 | 31 | 39 |
| Vacuum cleaner, 20 dB below | 40 | **40** | 40 | 40 | 40 | 40 | 40 | 40 |
| Vacuum cleaner, 10 dB below | 40 | **39** | 39 | 39 | 37 | 33 | 37 | 39 |
| Rain, 20 dB below | 40 | **40** | 40 | 40 | 39 | 36 | 38 | 40 |
| Rain, 10 dB below | 36 | **34** | 34 | 32 | 30 | 24 | 25 | 37 |
| White noise, 20 dB below | 40 | **40** | 40 | 40 | 37 | 34 | 38 | 40 |
| White noise, 10 dB below | 35 | **35** | 33 | 29 | 27 | 20 | 21 | 39 |
| Crow, 10 dB below | 36 | **35** | 34 | 34 | 33 | 32 | 37 | 38 |
| Crow, equally loud | 27 | **27** | 27 | 26 | 26 | 25 | 33 | 28 |
| Hen, 10 dB below | 37 | **37** | 37 | 37 | 37 | 37 | 39 | 39 |
| Hen, equally loud | 33 | **31** | 31 | 29 | 26 | 24 | 35 | 38 |
| Cat, 10 dB below | 38 | **38** | 38 | 38 | 38 | 38 | 40 | 40 |
| Cat, equally loud | 37 | **37** | 37 | 36 | 36 | 35 | 39 | 40 |
| Pig, 10 dB below | 38 | **37** | 37 | 37 | 36 | 35 | 40 | 40 |
| Pig, equally loud | 27 | **26** | 26 | 25 | 24 | 23 | 34 | 36 |

"Any animal" is barklog as it is now, at 0.1, but without leaving out the windows that score higher as
another animal. It shows what that rule costs and what it saves. Each animal is one of 8 clips of it,
and one run on 40 dogs is a small set.

Older versions of this page gave slightly different numbers for "Before", such as 2 false alarms
and 24 dogs in rain. The clips now have a second of silence, or of the noise, around them, because
a microphone that is always on hears that too.

YAMNet also has a "Bark" class. It looks better on clean clips, but in noise it loses out. That was
measured on ESC-50 with an earlier version, one hearing and one window: with white noise 20 dB below
and the same 2 false alarms, "Bark" and its close relatives found 28 of 40 where "Dog" found 37.
"Dog" may also react to growling or whining.

### Speech and music

`tools/evaluate_musan.py` on [MUSAN](https://openslr.org/17): 60.4 hours of speech and 42.6 hours
of music, played as recorded. Each cell counts bouts, as the log would show them. There should be
none.

| | 0.05 | **0.1** | 0.15 | 0.2 | 0.3 | 0.4 | Before |
|---|---|---|---|---|---|---|---|
| Speech, false alarms per hour | 0.43 | **0.12** | 0.02 | 0.02 | 0.02 | 0.02 | 0.55 |
| Speech, in all 60.4 hours | 26 | **7** | 1 | 1 | 1 | 1 | 33 |
| Same, with `min_windows = 1` | 246 | **100** | 51 | 33 | 13 | 9 | 33 |
| Music, false alarms per hour | 0.12 | **0.07** | 0.07 | 0.02 | 0.02 | 0.00 | 0.07 |
| Music, in all 42.6 hours | 5 | **3** | 3 | 1 | 1 | 0 | 3 |
| Same, with `min_windows = 1` | 15 | **6** | 4 | 3 | 1 | 1 | 3 |

- The kind of speech matters a lot. All 7 false alarms came from 40.0 hours of US government
  recordings, and none from 20.4 hours of audiobooks.
- Nobody has listened to the false alarms, so a real dog may be among them.
- The set has no TV sound. Speech and music stand in for it, without the dogs, effects and
  laughter that TV also has.

### Other sounds

`tools/evaluate_sounds.py` on ESC-50 (2,000 clips), 3,930 clips from
[FSD50K](https://zenodo.org/records/4060432) and the 103 hours of MUSAN. Each cell counts clips in
which barklog logs a bout of that sound, and for MUSAN it counts bouts. barklog uses 0.1, and there
is no setting for it.

| | 0.05 | **0.1** | 0.15 | 0.2 | 0.3 | 0.4 |
|---|---|---|---|---|---|---|
| **Howling**, found of 32 | 26 | **24** | 22 | 17 | 14 | 13 |
| False alarms, of 3,873 FSD50K clips | 39 | **11** | 8 | 6 | 4 | 2 |
| False alarms, of 2,000 ESC-50 clips | 17 | **9** | 7 | 3 | 1 | 0 |
| False alarms in 103 hours of speech and music | 0 | **0** | 0 | 0 | 0 | 0 |
| **Doorbell**, found of 144 | 69 | **50** | 39 | 33 | 24 | 23 |
| False alarms, of 3,786 FSD50K clips | 45 | **15** | 5 | 2 | 2 | 0 |
| False alarms, of 2,000 ESC-50 clips | 3 | **2** | 1 | 1 | 0 | 0 |
| False alarms in 103 hours of speech and music | 13 | **2** | 2 | 1 | 0 | 0 |
| **Breaking glass**, found of 240 in FSD50K | 120 | **114** | 109 | 106 | 97 | 83 |
| Found of 40 in ESC-50 | 24 | **23** | 23 | 23 | 21 | 20 |
| False alarms, of 3,690 FSD50K clips | 29 | **20** | 15 | 12 | 11 | 9 |
| False alarms, of 1,960 ESC-50 clips | 0 | **0** | 0 | 0 | 0 | 0 |
| False alarms in 103 hours of speech and music | 0 | **0** | 0 | 0 | 0 | 0 |
| **Whining**, found of 25, not offered | 13 | **6** | 1 | 0 | 0 | 0 |
| False alarms, of 3,873 FSD50K clips | 116 | **39** | 4 | 0 | 0 | 0 |

- **Howling:** false alarms come from roosters, barks, sirens and crying. 31 of the 32 howls are logged
  as barking too. The 32 come from a few dogs only, several clips from each.
- **Doorbell:** it hears some kinds of bell and not others, so try yours. Other bells, telephones and
  single notes of music set it off.
- **Breaking glass:** if a window sounds more like dishes, cutlery, coins or keys, it doesn't count.
  Some of them still set it off.
- **Whining** is left out. The score is as high for barking: 31 of the 39 false alarms are barks. 17 of
  the 25 whines are logged as barking already.
- FSD50K has more bells, dishes, alarms and dogs in it here than a home would, to make it hard. So its
  counts say what sets barklog off, not how often that happens.
- FSD50K has no label for howling or whining. Those clips were picked by their title and
  description, and nobody has listened to them.
- The settings were chosen on the same FSD50K clips, so those numbers are a little optimistic. MUSAN was
  not used for choosing.
- Quieter sounds and background noise were not measured for these three.

A sound is recognised like a bark: heard twice, with two windows in a row. What did less well:

- **One window instead of two:** finds more of all three, with several times the false alarms.
- **Adding "Ding" to the doorbell:** finds many more, but far too much else sets it off.
- **Adding "Glass" or "Breaking" to breaking glass:** at least twice the false alarms.
- **For whining, only windows where it scores higher than "Bark":** hardly any whines are left.

### Your own dog or another

`tools/evaluate_own_dog.py` on two public sets in which every dog has a name: 10 dogs recorded by
[Yin and McCowan](https://archive.org/details/dog_barks), and 40 dogs from online videos in
[DogSpeak](https://huggingface.co/datasets/ArlingtonCL2/DogSpeak_Dataset). One dog plays your own and
another the neighbour's, in 90 and 200 pairs. barklog learns from the earlier recordings of both and
is tried on later ones. A clip is right if most of its barking goes to the right dog. Guessing
gets 50%.

| | Yin and McCowan | Same, equal noise | DogSpeak | Same, equal noise |
|---|---|---|---|---|
| Only a threshold, the best for each pair | 57% | 54% | 54% | 52% |
| **Learned from all recordings** | **83%** | **87%** | **73%** | **70%** |
| Your own dog | 83% | 87% | 72% | 70% |
| The other dog | 83% | 87% | 73% | 70% |
| Pairs that `learn-dog` accepts | 82 of 90 | 84 of 90 | 120 of 200 | 99 of 200 |
| Learned, only those pairs | 84% | 87% | 77% | 73% |
| One pair in ten is below | 71% | 79% | 55% | 58% |
| Learned from 60 s of each dog | 80% | 84% | too few dogs | too few dogs |
| Learned from 20 s of each dog | 77% | 78% | 70% | 68% |
| Clips of the other dog with any of it logged as yours | 33% | 24% | 28% | 30% |
| Two dogs taking turns, both logged | 74% | 71% | 31% | 30% |

What about a dog that it did not learn from, such as one on TV? The share of its clips that was not
taken for your own:

| Other dogs it learned | Yin and McCowan | Same, equal noise | DogSpeak | Same, equal noise |
|---|---|---|---|---|
| 1 | 41% | 58% | 47% | 56% |
| 3 | 57% | 66% | 59% | 59% |
| 6 | 65% | 68% | 62% | 62% |

- "Equal noise" means that every clip is made equally loud and gets the same white noise, 20 dB below the
  bark. Otherwise barklog could tell the dogs apart by the room or the microphone. The noise can't hide all
  of that.
- DogSpeak clips last about a second, and there is about half a minute of barking to learn from for most
  dogs, so there is less to go by. For two dogs taking turns, one clip of each
  was played with about 2 seconds between them.
- In a real home, distance and walls make the two dogs differ more than here, which may help, and other
  noise may hurt. Nobody has tried it.
- Clips in which barklog hears no dog at all are left out. Nobody has listened to the clips.
- The last table and the rows with 60 and 20 seconds use random picks. Another run of them came out up to
  14 percentage points different for a single number, and mostly within 5.
- Only the default threshold was measured.
- Few DogSpeak dogs have much barking to learn from. The row with 20 seconds has 164 and 126 pairs there.
- The settings were chosen on the same recordings, so the numbers are a little optimistic.

It works on YAMNet's 521 scores for each window, with one weight for each score. The last 8
windows with barking decide together. What was also tried:

- **YAMNet's inner values instead of its scores:** no better, and harder to get at.
- **Deciding by 4 windows:** wrong more often in long barking.
- **Deciding by the whole bout:** hardly better, and misses more often that the other dog answers.
- **Drawing the line without recordings kept aside:** with few recordings of one dog, most of its barks
  went to the other one.

### How much computing it takes

Running the model is the slow part. `barklog run` does it a second time for a window only if that can change
what is logged. Neither a window that scores higher as another animal nor one with a first "Dog" score
below `release` squared can. Until 2026-12-27 only the first of these two was skipped. The share of
windows that need the second run, from `tools/evaluate_esp32.py` on ESC-50 and MUSAN, at the defaults:

| | Second run needed |
|---|---|
| Speech, 60.4 hours | 0.8% of the windows |
| Music, 42.6 hours | fewer than 0.05% |
| 392 clips of other sounds | 5% |
| 40 dog clips | 70% |
| Same, rain 10 dB below the bark | 49% |

- The log stayed the same. That was checked once, with a script that is not kept here: every bout in the
  ESC-50 clips above and in MUSAN, with its times and peak, also with a lower `release`, one window in a
  row, other dogs kept apart or other sounds on. So did the rows that `--calibrate` stores.
- On the cloud computer where this was measured, a window without the second run took 0.95 ms of computing
  and one with it 2.55 ms. Removing the noise is part of the difference. Nobody has timed it on a Raspberry
  Pi, where both take longer.
- The tool starts a window twice as often as barklog does, which hardly changes the shares.
- `--calibrate` stores scores from 0.05, so it needs the second run a little more often. Other sounds have a
  limit of their own.
- `barklog analyze` doesn't skip these runs, because it shows the highest score even when that is too
  low for a bark.

### How a bark is recognised, and what else was tried

1. Each window is scored twice, as it is and with steady noise taken out, unless the first score
   already rules out a bark. The two "Dog" scores are
   multiplied and the square root taken. Most false alarms do well only once.
2. A window that scores higher as the voice of another animal, such as a pig or a cat, counts as 0.
   Frogs, insects, mice, snakes and whales are not among them, and neither are sounds that are no
   voice: hooves, cowbells, wings and hissing.
3. Two windows in a row have to reach the threshold. Because of that it can be low.

The threshold and the way of combining the scores were chosen on other sounds than the ESC-50 table
shows: 388 dog clips (every third one for the noise removal), 2,339 other clips and 260 noises from
[FSD50K](https://zenodo.org/records/4060432), without any recording that ESC-50 also has. The
numbers are still a little optimistic:

- Two earlier versions were also measured on ESC-50, and the results led to steps 1 and 2. The first
  took too many of its animals for dogs. The second found too few dogs in its rain.
- Half of MUSAN was used for choosing too. In the other half, false alarms from speech went from 18
  to 5.

### Other animals

Step 2 keeps a cat or a pig out of the log, and costs barks while another animal calls. The first
table shows both. Without it there are 6 false alarms instead of 3. With it, a dog is missed more often
while a hen, a cat or a pig is as loud as the bark, and sometimes when they are 10 dB quieter. With an
equally loud crow, most of the loss against "Before" comes from steps 1 and 3 instead: 33 found
before, 28 without step 2, 27 with it. A crow 10 dB quieter costs barks too, and there it is step 2:
37 before, 38 without it, 35 with it.

Can it cost less? This was tried on FSD50K, with none of ESC-50's recordings: 175 dog clips, each
mixed with a crow, a hen or rooster, a gull, a cat, other birds, farm animals, a frog and a cricket,
10 dB below the bark and equally loud, which gives 2,800 mixes. The false alarms are from 3,610 clips
without a dog, 1,927 of them animals. The script for this is not kept here, and it ran once.

| | False alarms, of 3,610 | Dogs found, of 2,800 |
|---|---|---|
| No step 2 | 113 | 2,064 |
| As it was until now: any of 51 animal sounds | 74 | 1,961 |
| **Now: without the 18 named below** | **74** | **1,973** |
| As it was, but the animal has to score 1.5 times higher | 79 | 1,983 |
| Twice as high | 84 | 1,999 |
| Three times as high | 91 | 2,018 |
| Higher in the second hearing instead of the first | 85 | 2,004 |
| Higher in both hearings | 97 | 2,047 |
| Kept if "Bark" scores at least 0.3 times "Dog" | 77 | 1,976 |
| Scored lower the more the animal wins, instead of 0 | 78 | 1,975 |

- **Frogs, insects, mice, snakes, whales, hooves, cowbells, wings and hissing** went out of the list,
  18 of the 51. Taking them out costs nothing here. 11 of the 12 dogs gained in the table are in the
  mixes with a frog or a cricket. What matters more is steady noise, where the model hears these
  sounds and they hid barks: of 175 dogs in white noise 10 dB below the bark, 132 are found instead
  of 126, and of 3,150 in nine kinds of steady noise 2,485 instead of 2,476. In the first table, the rows with rain and
  white noise gained up to 2 dogs each. Of 417 clips of frogs and insects alone, one is taken for a dog,
  with step 2 or without. The clips have no mice, snakes, whales, hooves or flapping wings alone, so
  for those it was not measured. With one window in a row, which is not the default, it does cost a little:
  [the trial for small boards](esp32.md) counts 22.0 false alarms of 392 where it counted 21.5.
- **Everything else trades one for the other:** about one more false alarm for every four barks gained.
  An animal alone is far more common than one that calls at the very moment the dog barks, and a dog
  that goes on barking is still found in the windows between the calls. So the rule stays as strict as
  it was for cats, farm animals and birds. Nobody has measured this in a home with such animals.
- In the 103 hours of MUSAN, step 2 prevents 2 of 9 false alarms in speech and none in music, by the
  same script. The change to the list makes no difference there.

What did less well on the FSD50K clips:

- **Only a lower threshold with two windows:** more barks found, but no fewer false alarms.
- **Only the cleaned-up sound:** better in steady noise, worse for quiet barks.
- **Taking out noise measured over the last 10 seconds:** hardly better than within one window, and
  it has to remember the past.
- **A filter against low rumble:** no clear gain.
- **Adding related classes such as "Bark" and "Growling", or subtracting "Speech":** no gain at the
  same number of false alarms.
- **Leaving out windows that score higher as a human sound too:** loses barks over a crying baby or
  talking.
