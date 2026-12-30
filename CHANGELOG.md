# Changelog

## 0.5.0

- Packaging: renamed the distribution and Python package from `raptor-vision` / `raptor_vision` to `raptor-optics` /
  `raptor_optics` because `raptor-vision` is already taken by an unrelated project on PyPI. `DEFAULT_PREFIX = "rv_"` in
  `raptor_optics.frigate` is preserved unchanged for backward compatibility with existing Frigate configs.
- Providers: added typed `ProviderAuthError(status_code)` (raised on HTTP 401/403, preserving `str(exc) == f"http {status_code}"`)
  and `ProviderCooldownError(reason, retry_after)` (raised when a model is skipped during cooldown, preserving `"cooling down"` in
  `str(exc)`). Both subclass `ProviderError` and are lazily exported from `raptor_optics`.
- Breaking: trimmed single-consumer and zero-consumer modules down to the 10 shared core modules:
  - Removed Kestrel-only `segment`, `refine`, `entry`, and `owl` (moving to Kestrel) and the `[segment]` / `[entry]` extras.
  - Removed Osprey-only `interest` and `heat` (moving to Osprey) and the root `interest` export.
  - Removed unused `cli`, `__main__`, and `telemetry` modules.
  - Removed unused `numpy` and `onnxruntime` dev dependencies.

## 0.4.1 (2026-12-18)

- Providers: a refused key (401/403, e.g. a blocked or revoked LiteLLM key) now backs off per model for 1 h, doubling to a
  day, instead of being retried on every call.

## 0.4.0 (2026-12-01)

- Shared pieces for the products (see docs/shared-api.md): `FrigateClient.latest/recording_snapshot/events/profiles/active_profile/zone_states`,
  public version gate (`minor_of`, `is_supported`), `heat` (event heat helpers), `schema.validate_fragment` (extra `[validate]`),
  `mapstore.safe_name`.
- `parse_regions(coords=...)` and `Labeller(coords=...)`: settle pixel versus per-mille coordinates explicitly (the old guess stays the default).
- Tests for `OnnxSegmenter`, `FrigateClient.schema()` and the OWLv2 entry pass (model mocked).
- Frigate writer: `Removal` (delete only items the writer created), `SettingChange` (object filters, review, stationary, audio; hand-set
  keys refused), `ProfileChange` plus `Writer.activate_profile` (Frigate 0.18 Profiles), `Writer.select_zones` (runtime zone sets for
  per-preset zones), `Writer(validate_schema=True)`. Extras `[validate]` (jsonschema) and `[yaml]` (PyYAML).
  Research result: Profiles are global and cannot carry per-preset zone sets (docs/frigate-writer.md).
- Docs: the three losing Round 10 drawing designs and a shared frame-source interface are marked dropped.
- `mapstore`: public `MapStore.get(camera, kind, map_id)`, `list(camera, kind=None)` (newest first, records only) and `delete(camera, kind, map_id)`.
- `ProfileSettingChange`: the track override is `path=("objects",), values={"track": [...]}` (the old `("objects","track")` path could not hold a list).
- Frigate writer: read-back of `SettingChange`/`ProfileSettingChange` compares nested dicts as a subset, so Frigate's default-filled
  nested nodes (for example `record.alerts`) no longer fail the check and roll back.
- Frigate writer: `ProfileSettingChange` (settings inside a profile); `SettingChange` also takes `record`, `detect` (width, height, fps) and `ffmpeg` (hwaccel_args).
- CI job `frigate-live` runs `tests/test_frigate_live.py` against a disposable Frigate 0.18.3 (CPU detector, synthetic video, config in `tests/frigate_ci/`).
- `SettingChange` rollback deletes a node the YAML never had (e.g. `review.alerts`) instead of leaving `alerts: {}` behind.

## 0.3.0 (2026-11-30)

- Package root exports the common names lazily (`Frame`, `Region`, `Labeller`, `ProviderConfig`, `TaskConfig`, `Writer`, ...)
  and `__version__`. Additive; submodule imports are unchanged.
- Packaging: classifiers, URLs, `py.typed` verified in the wheel, install smoke test (`scripts/smoke.py`), release workflow
  that builds and checks the wheel and sdist (it publishes nothing).
- Frigate writer: more tests (all-or-nothing plans, non-admin token, backup-file rollback fallback, failed rollback reporting,
  locked masks), and an opt-in integration test against a real Frigate container (`RV_FRIGATE_URL`).
- Frigate writer fixes found by the real-container test: read-back now waits for Frigate's asynchronous apply (it falsely
  failed and rolled back on a real Frigate); zones with objects the camera does not track are refused at plan time;
  Frigate 0.17 zones without `enabled` no longer fail read-back.
- Docs: `docs/contract.md` answers the open scene-layer contract questions. Community files: CONTRIBUTING, SECURITY.

## 0.2.0

The labeller after the 2026-11 bake-offs (docs/bakeoff-2026-11.md).

- `label`: a chat provider draws whole-frame polygons by default; `TaskConfig.fallback` models are tried in order when a call
  fails or returns no usable region (`strict` raises only when every model failed). Decision models and tile grids are for
  naming or voting on a region.
- `label`: `Labeller(vote=...)` and `vote_regions`: per-pixel majority of 2 or 3 models (trial, off by default).
- `label`: `parse_regions` accepts a missing confidence (0.5), 0..1000 or pixel coordinates, and percent confidences.
- `entry` (new): `propose_entries`, `match_confirmed` (Pillow template match), `protect`. Optional `[entry]` extra
  (transformers, torch) adds OWLv2 zero-shot and image-guided detection.
- Docs: "Choosing models" in the README with the recommended task configs.


- `frigate`: the shared, safe Frigate config writer (`FrigateClient`, `Writer`, `Change`). Read-only by default. See docs/frigate-writer.md.

## 0.1.0

First release: the scene layer, merged from Osprey Assist and Kestrel. No consumer has switched to it yet.

- `types`: `Frame`, `Region`.
- `providers`: `ProviderConfig` (all keys of both products, including `private` and `extra_body`), chat and decisions
  providers, call budget, per-model cooldown.
- `tasks`: `TaskConfig` and `parse_task`.
- `labels`: one 17-label vocabulary, shared criteria sentences, `wall_eaves` as an alias of `building`.
- `label`: `Labeller` (tile/decider labeller and chat whole-picture labeller, rules floor, never raises on a model failure).
- `geometry`, `interest`, `mapstore`.
- Optional `[segment]` extra: `segment` and `refine` (numpy, onnxruntime).
