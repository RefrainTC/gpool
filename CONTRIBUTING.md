# Contributing to gpool

Thanks for helping. Bug reports, fixes, docs and new ideas are all welcome.

## Before you start

For anything bigger than a small fix, open an issue first and describe the problem you want to solve. gpool is meant to stay small, so some good ideas won't fit; it's better to find that out before you write the code. [docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) lists what was left out on purpose.

## Development setup

There is nothing to install. Clone the repository and run:

```bash
python3 -m unittest discover -s tests       # the tests (they also run on Python 3.8 in CI)
python3 gpool.py demo                        # a fake pool at http://127.0.0.1:8650/?token=demo
GPOOL_URL=http://127.0.0.1:8650 GPOOL_TOKEN=demo python3 gpool.py status   # the CLI against the demo
```

[AGENTS.md](AGENTS.md) has a map of `gpool.py`: where the scheduler, the policies, the dashboard data and the installer live. Read it even if you're not an agent.

## Rules that keep gpool easy to install

- **One file, standard library only.** No new dependencies, no build step. The dashboard is one HTML file with vanilla JS.
- **Python 3.8.** No `match`, no `X | Y` unions evaluated at runtime, no `str.removeprefix`.
- **Every user-visible string in both languages**, with `tr("English", "中文")` in Python and the dashboard. If you don't write Chinese, put the English text in both places and say so in the pull request; someone will translate it.
- **A test for every behavior change.** `tests/test_logic.py` has fixtures (`sample_conf`, `make_pool`) for a small pool with a workstation, a lendable desktop and two Slurm clusters.
- **Nothing personal in the repository.** Use the generic names from the tests and the demo (`ws`, `desktop`, `cluster1`, `alice`, `bob`) in code, docs and screenshots, and never commit a token.

## Pull requests

- Keep each pull request to one change, and say what it changes and why.
- Run the tests, and if you touched the dashboard, look at it in the demo in both light and dark mode.
- Update the docs and `CHANGELOG.md` (under "Unreleased") when behavior changes.

## Working with an AI agent

Many changes to gpool are made by coding agents, and that's fine. Point the agent at [AGENTS.md](AGENTS.md) first and review its work as you would a person's: run the tests yourself and read the diff.
