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

## Known limits

- **`list_issues` opens a new connection for every page.** A normal repo needs one page. A repo that is mostly pull requests can need up to 10 pages in a row, so the call is slower. Upgrade: reuse one connection for all pages.
