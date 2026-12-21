# Contributing to ManaWoW

Thanks for your interest in ManaWoW! Contributions of all sizes are welcome: bug reports, protocol fixes, world-data importers, tooling and documentation improvements.

ManaWoW is an experimental WoW 3.3.5a server emulator written in Python. Please keep changes focused and consistent with the existing architecture described in [DOCUMENTATION.md](DOCUMENTATION.md).

## Development setup

Dependencies and the Python toolchain are managed with [uv](https://docs.astral.sh/uv/). The Python version is pinned in `.python-version`, dependencies are declared in `pyproject.toml`, and exact versions are locked in `uv.lock`.

```bash
git clone https://github.com/hyperdev08/manawow.git
cd manawow

# Create .venv, install the pinned Python and all dependencies (including the dev group)
uv sync --dev

# Optional: create the local config
cp config/config.example.yaml config/config.yaml

# Initialize the split databases and build the world database
uv run python tools/init_db.py
uv run python tools/import_wotlk_db.py
```

The repository ships no `.db` files; `data/world.db` is rebuilt from the pinned CMaNGOS dump by `tools/import_wotlk_db.py` (downloaded once and verified by SHA-256). See [DOCUMENTATION.md](DOCUMENTATION.md#quick-setup) for terrain data, client setup and server commands.

All commands should be run through `uv run` so they use the project environment:

```bash
uv run python run_servers.py
```

## Running tests

```bash
uv sync --dev
uv run pytest              # unit tests + end-to-end protocol self-test
uv run pytest -m "not slow"  # unit tests only
```

Some tests need the generated `data/world.db`; they skip automatically when it is absent. CI builds the world database and runs `uv run pytest -v` on Python 3.11 and 3.13 (see `.github/workflows/tests.yml`).

For a quick protocol check without a client:

```bash
uv run python tools/protocol_selftest.py
```

## Linting and formatting (Ruff)

Ruff is configured in `pyproject.toml` (`line-length = 88`, `target-version = "py311"`, rules `E`, `W`, `F`, `I`, `UP`, `B`, ignoring `E501`).

```bash
uv run ruff check           # lint
uv run ruff check --fix     # apply safe auto-fixes
uv run ruff format          # format (double quotes, 88 columns)
uv run ruff format --check  # verify formatting without rewriting files
```

The existing codebase still has a large number of pre-existing lint findings (~830 at the time uv/Ruff were adopted), so:

- Run Ruff on the files or packages you touch rather than reformatting the whole repository in an unrelated PR.
- Keep the cleanup of existing findings in dedicated, reviewable PRs (one package or rule family at a time).
- New code should be clean under the configured rules and formatted with `uv run ruff format`.
- Do not mix large formatting-only changes with functional changes.

## Submitting changes

1. Fork the repository and create a topic branch from `main`, e.g. `feat/combat-mitigation` or `fix/loot-quest-items`.
2. Make focused commits with clear messages (`feat:`, `fix:`, `docs:`, `ci:`, `refactor:`).
3. Add or update tests for behavior changes, including regression tests for bug fixes.
4. Update `README.md` / `DOCUMENTATION.md` when user-facing behavior, setup steps or supported features change.
5. Run the relevant tests locally (and Ruff on the files you changed).
6. Open a pull request against `hyperdev08/manawow:main` describing what changed and why, and link related issues with `Closes #N`.

Please avoid committing generated artifacts such as `data/*.db`, `logs/`, `data/cache/`, `data/client/`, `.venv/` or `.ruff_cache/` — they are gitignored and should stay local.

## Reporting bugs and requesting features

Open a GitHub issue with:

- What you expected to happen and what actually happened.
- Steps to reproduce, relevant logs (`logs/`) or packet dumps when applicable.
- Your OS, Python version (`uv run python --version`) and client build (3.3.5a build 12340).
- Whether the issue involves a specific spell, quest, creature, item or map.
