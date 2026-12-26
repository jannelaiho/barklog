# About this project

- **Goal:** tell people whether, when and for how long their dog barked while they were out,
  without a camera, a cloud or stored audio.
- **First version does:** listen with a microphone, recognise barking on the device, log each
  bout, show today and the week, and send a notification if asked to.
- **Version 1.0 adds:** a daily digest.
- **It leaves out on purpose:** video, accounts and cloud services. Telling dogs apart is an idea
  for later.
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

- **Commits:** the author is Claude, `noreply@anthropic.com`. Merge commits carry the owner's
  no-reply GitHub address. No personal address, ever.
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
- **Costs:** none without the owner's yes.

## Later decisions

- 2026-12-26: YAMNet's "Dog" score is used and not "Bark", because it finds far more barks in
  background noise at the same number of false alarms. See [tuning](tuning.md).
- 2026-12-26: GitHub can't check for the independent review. It would need a status that only the
  merge helper sets, and agents have no access to set one. So this rule holds only because
  everyone merges with the helper.
- 2026-12-26: the owner's agent blueprint, which these rules come from, stays out of this
  repository. Agents in the owner's project find it in the project files.
