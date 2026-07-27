# Contributing

Contributions are welcome. Keep changes scoped and include synthetic fixtures
for every new rollout shape.

## Development

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
.\.venv\Scripts\python -m unittest discover -s tests -v
```

Never use a real user's Codex home in tests. Tests must set `CODEX_HOME` and
`CTXGIT_DATA_HOME` to temporary directories.

## Pull requests

- Explain the observed input format and expected output invariant.
- Add or update a synthetic fixture.
- Include dry-run, failure, and recovery coverage for write-path changes.
- Do not weaken unknown-format refusal without a documented compatibility case.

