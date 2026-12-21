# ManaWoW

ManaWoW is an experimental, asyncio-based Python private server for **World of Warcraft 3.3.5a (build 12340)**.

> **Disclaimer:** This project is for educational and reverse-engineering research purposes only. Running private servers may violate Blizzard's Terms of Service depending on your jurisdiction. Use at your own risk.

## Getting started

Dependencies and the Python toolchain are managed with [uv](https://docs.astral.sh/uv/) and declared in `pyproject.toml` (locked in `uv.lock`, Python version pinned by `.python-version`).

```bash
# 1. Install dependencies (creates .venv and installs Python 3.11 if needed)
uv sync

# 2. (Optional) Create your local config — without it the example config is used
cp config/config.example.yaml config/config.yaml

# 3. Initialize the split databases (data/auth.db + data/characters.db)
uv run python tools/init_db.py

# 4. Build data/world.db from the pinned CMaNGOS 3.3.5a dump
#    (downloads once, verifies SHA-256, then imports)
uv run python tools/import_wotlk_db.py

# 5. Create a test account
uv run python tools/create_test_account.py TEST TEST

# 6. (Optional) Download extracted terrain/VMaps/MMaps for real LOS + pathfinding
uv run python tools/fetch_client_data.py --preset starter

# 7. Start the servers
uv run python run_servers.py
#    Or run auth and world separately:
#    uv run python run_auth.py
#    uv run python run_world.py
```

Log in with username `TEST` and password `TEST`.

## Running the tests

```bash
uv sync --dev          # installs the dev group (pytest, ruff)
uv run pytest          # unit tests + end-to-end protocol self-test
uv run pytest -m "not slow"   # unit tests only
```

CI runs the same suite on GitHub Actions (Python 3.11 and 3.13) for every push to `main` and every pull request.

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the development setup, testing and Ruff guidelines.

Read [DOCUMENTATION.md](DOCUMENTATION.md) for:
- Full feature list
- Importing the CMaNGOS 3.3.5a world database
- Client setup (realmlist, nameplate CVars, addons)
- Verifying the protocol
- Project layout

## Requirements

- Python 3.11+ (uv installs the version pinned in `.python-version`)
- Runtime dependency: `pyyaml`
- Dev dependencies: `pytest`, `ruff`

All of these are declared in `pyproject.toml`; the old `requirements*.txt` files were removed.