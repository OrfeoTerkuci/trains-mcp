# Contributing

Thanks for taking a look. This is a small project maintained in spare time, so replies can take a
few days.

## Before you start

For anything larger than a small fix, open an issue first and describe what you want to change.
That saves you from writing a pull request that doesn't fit the project.

## Setup

You need [uv](https://docs.astral.sh/uv/). It installs the right Python version for you.

```sh
uv sync
```

## Checks

CI runs these on every pull request. Run them locally before you push:

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
uv run ty check --error-on-warning
```

The tests never call the network. Every HTTP request is mocked with respx and served from the
files in `tests/fixtures/`.

## Fixtures

The fixtures are recorded from the live iRail API, with a second between the requests:

```sh
uv run python scripts/record_fixtures.py
```

The tests check exact times and trains, so update them when you record again. If a test needs
something the recording doesn't have, such as a cancelled train, change the response in the test.

## Pull requests

- Keep each pull request to one change, with tests where the behaviour changes.
- Write commit messages as a short imperative subject (`Add …`, `Fix …`), with a body explaining
  why when it isn't obvious.
- Pull requests are squash-merged once CI passes.
