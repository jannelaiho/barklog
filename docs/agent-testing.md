# Testing

`scripts/dev/check` runs format, lint, types, unit tests and a build. CI runs the same command
on x86 Linux with Python 3.11 and 3.13, and on ARM Linux, macOS and Windows with one of them. macOS runs in
pull requests only. The script downloads the 4 MB YAMNet model once, because the sound tests skip
themselves without it.

CI also runs `scripts/dev/check-service` on ARM Linux. It installs barklog twice with `install.sh`,
then starts, crashes and stops the service, without a microphone and with a pretend one that plays
`dog.wav`. It changes the whole system, so it refuses to run outside CI.

In pull requests, CI runs `scripts/dev/check-docker` on x86 and ARM Linux. It builds the Docker image,
analyzes `dog.wav` in it, logs a bark from the same pretend microphone, and checks that a new container
keeps the log. It deletes barklog's volume in Docker, so it refuses to run outside CI too.

- A test counts only once you have seen it fail. Break the rule it guards, watch the test
  notice, put the rule back, and say in the pull request which rule and which test.
- Check what the user gets: the bouts in the log, the text of `barklog today`, the message sent.
- Pass times in. No test may depend on today's date, the time zone or the speed of the machine.
- Bout logic is tested with made-up scores in `tests/test_events.py`. Use real sound only for
  what needs the classifier.
- A new recording in `tests/fixtures/` needs a licence that allows it and a line in the README
  there. Never commit a recording from someone's home.
- If a change alters what a test expects, update the test in the same pull request and say why. A
  skipped test is not a pass.
- Delete a flaky test only after checking that the flakiness isn't a real fault, in a pull request
  of its own that names the lost coverage.
- Trust the exit code, not a search for "FAIL". Never end your turn while tests run.

After a change to detection or its defaults, also run `tools/evaluate_esc50.py` and
`tools/evaluate_musan.py` before and after, and put both results in the pull request. The second
one needs a 10 GB download and then takes a few minutes. For the other sounds, run
`tools/evaluate_sounds.py`, which takes about 20 minutes.

A cloud machine has no microphone and is not a Raspberry Pi. Long runs, sound pickup and heat
can only be checked on the real device, so list them under "Not verified".
