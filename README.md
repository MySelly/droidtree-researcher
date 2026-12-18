# DroidTree Researcher

A Python CLI application that helps Android developers discover, evaluate, analyze and synchronize compatible development resources (device trees, kernels, vendor repos and ROMs) for a given device codename.

## Status

Under incremental development:

- [x] Stage 1 — CLI foundation
- [x] Stage 2 — GitHub repository discovery
- [x] Stage 3 — Repository evaluation and scoring
- [x] Stage 4 — Android version detection
- [x] Stage 5 — Device tree / kernel / vendor analysis
- [x] Stage 6 — Dependency relationship detection
- [x] Stage 7 — Branch selection
- [x] Stage 8 — Local manifest generation
- [x] Stage 9 — Safe repository synchronization
- [ ] Stage 10 — ROM research
- [ ] Stage 11 — Reports and SQLite history
- [ ] Stage 12 — Tests, docs, polish

## Development

```bash
uv sync
uv run droidtree --help
uv run pytest
```
