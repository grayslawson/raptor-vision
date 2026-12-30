# Contributing

```
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
ruff check . && mypy --strict src && pytest -q
```

- The core imports only the standard library and Pillow. numpy and onnxruntime are optional (`[segment]`); CI runs the suite
  both with and without them.
- The Frigate writer is safety-critical: any change to `frigate.py` needs a test for the refusal and rollback paths.
- No product names, hostnames, addresses or keys in code, tests or docs.
- One topic per pull request; CI must be green. Use Conventional Commit PR titles (`feat`, `fix`, `perf`, `sec`/`security`, `docs`, `build`, `packaging`, `chore`, `ci`, `test`, `style`, `refactor`) — see [`docs/versioning.md`](docs/versioning.md) for the versioning scheme, automated Release PRs, and nightly train.
- Integration test against a real Frigate: start a throwaway container, then (config: `tests/frigate_ci/config.yml`, camera `cam`; CI runs this as the `frigate-live` job) `RV_FRIGATE_CAMERA=cam RV_FRIGATE_URL=http://127.0.0.1:5000 pytest tests/test_frigate_live.py`.
