# Skynet disruption recovery

Work in progress. All data is synthetic; the rules are exercise rules only.

## Status

| Part | State |
|---|---|
| Data models, SQLite store, seed/reset | Done |
| Rule checker, ranking, tests | Done |
| Agent tools, model adapters, Level 1 agent | Not started |
| API, Level 2, approval and apply | Not started |
| Failure handling, scenarios, reports | Not started |

## Run

```powershell
uv sync
```

```powershell
uv run python -m skynet.cli seed
```

```powershell
uv run pytest
```

## Layout

- `skynet/rules.py`: deterministic operating rules and objective
- `skynet/store.py`: scoped reads, seeding, maintenance writer
- `tests/oracle.py`: brute-force answer key (tests only, hidden from agents)
- `data/`: supplied fixtures, byte-identical to `data/manifest.json`
