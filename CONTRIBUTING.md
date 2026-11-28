# Contributing to ha-tonewatch

Thanks for helping improve the ToneWatch integration. Please search existing issues before opening a new one. For a bug, include your Home Assistant and ToneWatch versions, a short reproduction, relevant redacted logs, and whether ToneWatch runs as a Home Assistant App or elsewhere. Never attach a token, signed live URL, recording, or unredacted CAD data.

## Local development

The locked development environment uses Python 3.14 and Home Assistant 2026.10.4. The shipped integration continues to support Home Assistant 2026.2 and Python 3.13.

```sh
uv sync --locked --python 3.14
uv run ruff check custom_components tests
uv run ruff format --check custom_components tests
uv run mypy custom_components/tonewatch
uv run pytest
```

On Linux, run the full test suite before a pull request. Home Assistant's test harness imports Unix modules and does not run natively on Windows; WSL is suitable. CI also runs Hassfest and HACS validation.

Keep entity unique IDs and blueprint input keys stable. Add tests for changed behavior, update `strings.json` and `translations/en.json` together, and document changes a user will notice. Run both blueprint tests when changing automation examples. Use the upstream [ToneWatch API](https://github.com/JustBeanie/tonewatch) as the source for server payloads.

Security reports belong in [private vulnerability reporting](https://github.com/JustBeanie/ha-tonewatch/security/advisories/new), not public issues.

## Using AI tools

You're welcome to use AI assistants, code completion, or any other tools to
help write your contribution. Disclosure is optional. You are responsible for
everything you submit: make sure you understand it, that it's tested, and that
you have the right to contribute it. Contributions are reviewed on quality,
not on how they were produced.

A few limits keep reviews sane:

- One focused change per pull request. For anything large, open an issue
  first so we can agree on the approach, then send it in reviewable pieces.
- Be ready to explain every change and why it's needed.
- Don't touch unrelated code, reformat files you didn't change, or weaken
  tests to make them pass.
- Automated pull requests, issues, and comments need a human who has read
  them.

Oversized or unexplained changes may be closed without a full review.

## Code of Conduct

Everyone taking part in this project is expected to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).
