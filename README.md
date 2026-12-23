# One MCP Gateway

One local MCP server that lets Claude use GitHub and Google Calendar, and tells you which skill or connector to add for your work. (Full README comes in the last step.)

## Setup

Needs **Python 3.11 or newer** (the MCP SDK requires it).

```bash
git clone https://github.com/Aditya51002/MCP---Server.git
cd MCP---Server
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
```

Use `pip install -e .` (an editable install), not `pip install .`: the server reads `catalog.json` from the project folder.

CI installs from `requirements.lock` (exact versions with hashes). After you change dependencies in `pyproject.toml`, refresh it with:

```bash
.venv/bin/pip install uv
.venv/bin/uv pip compile pyproject.toml --extra dev --universal --generate-hashes --python-version 3.11 -o requirements.lock
```

## Limit GitHub to your own repos (recommended)

Set `GITHUB_REPOS` next to `GITHUB_TOKEN`, for example `GITHUB_REPOS="Aditya51002/MCP---Server"` (several repos: separate them with commas). The gateway then refuses any other repo before it sends anything to GitHub, whatever the letter case. Without it, the gateway can read every repo your token can see. The token should be limited to the same repos too, so each setting backs up the other.

## Known limits

- **`list_issues` opens a new connection for every page.** A normal repo needs one page. A repo that is mostly pull requests can need up to 10 pages in a row, so the call is slower. Upgrade: reuse one connection for all pages.
