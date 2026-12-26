# Contributing

Bug reports, ideas and pull requests are welcome.

- **Something is wrong or missing:** open an issue. Say what you expected, what happened, and
  which computer and microphone you use. Please don't attach recordings from your home.
- **It could leak sound, logs or access to a computer:** report it privately, as
  [SECURITY.md](SECURITY.md) says.
- **You have a fix:** open a pull request with a short description. For anything large, open an
  issue first so we can agree on the approach.

```
scripts/dev/setup    # installs into .venv, needs Python 3.11 or newer
scripts/dev/check    # format, lint, types, tests, build
```

Your commits show the email address in your git settings, and they are public.

Audio must never leave the device, and nothing is stored or sent unless the user turned it on.
A change that breaks that won't be merged.

Much of this project is written and reviewed by AI agents. `CLAUDE.md` and `docs/agent-*.md` are
their rules, and you don't need to follow them.
