<h1 align="center">raptor-optics</h1>

<p align="center">
  Scene understanding and a guarded Frigate config writer shared by Kestrel and Osprey.
</p>

<p align="center">
  <a href="https://github.com/grayslawson/raptor-vision/releases"><img alt="Release" src="https://img.shields.io/badge/version-0.5.0-1d4ed8?style=flat-square"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square">
  <img alt="Core deps: Pillow" src="https://img.shields.io/badge/core-Pillow%20only-2f6f54?style=flat-square">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-2f6f54?style=flat-square"></a>
</p>

<p align="center">
  <a href="docs/frigate-writer.md">Frigate Writer</a> &middot;
  <a href="docs/shared-api.md">Shared API</a> &middot;
  <a href="docs/contract.md">Contract</a> &middot;
  <a href="docs/bakeoff-2026-11.md">Model Bake-offs</a> &middot;
  <a href="CHANGELOG.md">Changelog</a>
</p>

---

Give `raptor-optics` a camera frame and a model and it returns normalized labelled polygons (driveway, door, sky, street, and so on). It never moves a camera. Its only NVR write path is `raptor_optics.frigate.Writer`, which stays read-only until you explicitly pass `allow_write=True`.

Used by [Kestrel](https://github.com/grayslawson/kestrel) (zone and mask proposals) and [Osprey](https://github.com/grayslawson/osprey) (Assist and Survey for PTZ cameras). Both products run independently.

```mermaid
flowchart LR
  frame["Frame (JPEG)"] --> label["Labeller (chat / decisions / rules)"]
  cache["ResponseCache (opt-in)"] <--> label
  label --> regions["list[Region] (0..1 polygons)"]
  regions --> writer["frigate.Writer (allow_write=False by default)"]
  writer --> plan["Plan + Diff + Schema check"]
  plan --> apply["Backup + PUT + Read-back / Rollback"]
  apply --> frigate["Frigate 0.17 / 0.18"]
```

## Install

```sh
pip install raptor-optics            # core (Pillow only)
pip install "raptor-optics[validate]" # jsonschema
pip install "raptor-optics[yaml]"     # PyYAML (SettingChange)
```

Requires Python 3.11+. Ships `py.typed`; common names (`Frame`, `Region`, `Labeller`, `ProviderConfig`, `ProviderError`, `ProviderAuthError`, `ProviderCooldownError`, `TaskConfig`, `Writer`, and more) import lazily from the package root.

## Labelling and caching

- **Whole-frame chat labelling (default):** a chat provider draws normalized polygons across the full frame. `TaskConfig.fallback` tries backup models in order on failure or empty output; `Labeller(..., vote=("a", "b", "c"))` takes a per-pixel majority of 2 or 3 models.
- **Native-resolution tile cropping:** when using a tile `grid` or `decisions` provider, tiles are cropped at native image resolution. Only crops whose shorter side is below `MIN_TILE_W` (512 px) are upscaled with bicubic resampling so deciders do not reject small crops.
- **Opt-in response caching:** pass `cache=True`, a `ResponseCache` instance, or `cache_dir=...` to cache model replies keyed by model, JPEG bytes, labels, context, and mode/kind. Off by default.
- **Typed refusal and cooldown errors:** HTTP 401/403 replies raise `ProviderAuthError(status_code)` (a `ProviderError` subclass) and back off per model for 1 hour, doubling up to 24 hours. Calls skipped during cooldown raise `ProviderCooldownError(reason, retry_after)`.
- **Resilient defaults:** `label()` never raises on a model failure unless `strict=True`; it returns whatever the rules floor found.

## Guarded Frigate writer

`raptor_optics.frigate` is stdlib-only for zone and mask writes and stays read-only until `allow_write=True`. Every change goes through plan, diff, approval, backup, read-back verification, and rollback.

```python
from raptor_optics.frigate import Change, FrigateClient, Writer

client = FrigateClient("http://frigate:5000", token_file="/run/secrets/frigate")
writer = Writer(client, allow_write=True, validate_schema=True)

plan = writer.plan([
    Change("zone", "front", "rv_driveway", [(0.1, 0.5), (0.9, 0.5), (0.9, 0.95), (0.1, 0.95)], objects=("car",)),
])
print(plan.diff)
result = writer.apply(plan, approved_by="owner", backup_dir="/data/frigate-backups")
writer.rollback(result.handle)
```

| Operation | What it does |
| --- | --- |
| `Change(kind, camera, name, ...)` | Adds or updates a `zone`, `motion_mask`, or `object_mask` (Frigate 0.18 gets zones and masks; 0.17 gets zones only). |
| `Removal(kind, camera, name)` | Deletes a zone or mask only if this writer created it. Locked and foreign items are refused. |
| `SettingChange(camera, path, values)` | Merges allowlisted settings (object filters, review, stationary, audio, record, detect, ffmpeg). Hand-set keys are refused. Requires `[yaml]`. |
| `ProfileChange` / `ProfileSettingChange` | Defines Frigate 0.18 profiles and per-profile overrides; `Writer.activate_profile(name or None)` switches the global profile. |
| `Writer.select_zones(camera, on=..., off=...)` | Switches runtime per-zone ON/OFF states (used for per-preset PTZ zones). |
| `validate_schema=True` | Validates every fragment against Frigate's live config schema before writing. Requires `[validate]`. |

Safety invariants: refuses locked or hand-made items, refuses stale plans if config changed since planning, requires `approved_by` on privacy masks, backs up raw config before writing, waits for Frigate's asynchronous apply during read-back, and rolls back on failure. See [docs/frigate-writer.md](docs/frigate-writer.md) and [docs/shared-api.md](docs/shared-api.md).

<details>
<summary>Core Python types and helpers</summary>

- `Frame(jpeg, width, height, kind, ts, key="")`: `kind` is `"day"` or `"night"`; `key` is opaque to the library.
- `Region(label, polygon, confidence, source, refined, note, extra)`: polygon coordinates normalized to `0..1`.
- `raptor_optics.labels`: 17-label vocabulary (`wall_eaves` aliases `building`).
- `ProviderConfig` and `TaskConfig`: plain config dataclasses; `MapStore` keeps atomic JSON metadata plus named files per camera and kind.
- Shared helpers: `FrigateClient.latest/recording_snapshot/events/profiles/active_profile/zone_states`, version gate (`minor_of`, `is_supported`), `schema.validate_fragment`, and `mapstore.safe_name`.

</details>

<details>
<summary>Choosing models (November 2026 bake-off notes)</summary>

No model name is hard-coded in the library. In the [November 2026 bake-offs](docs/bakeoff-2026-11.md), a single whole-frame polygon call from an inexpensive vision model outperformed tile grids, box detectors, and segmenters at roughly `$0.0001` per frame.

| Use case | Primary | Fallback 1 | Fallback 2 |
| --- | --- | --- | --- |
| Fixed camera (Kestrel) | `glm-5.3-flash` | `hy4-flash` | `ling-3.0-flash-vl` |
| PTZ survey (Osprey) | `hy4-flash` | `glm-5.3-flash` | `ling-3.0-flash-vl` |

```python
task = parse_task("survey.label", {
    "mode": "model",
    "provider": "gw",
    "model": "hy4-flash",
    "send_frames": True,
    "min_confidence": 0.3,
    "fallback": [{"model": "glm-5.3-flash"}, {"model": "ling-3.0-flash-vl"}],
})
regions = Labeller(task, provider).label(frame)
```

- Leave segmenter refinement off for strong chat models; it produced no gain.
- Majority voting across three models scored `0.603` mIoU vs `0.577` single-model, within noise on 24 frames at 3x call cost.

</details>

## Osprey ecosystem

| Repository | Role |
| --- | --- |
| [`osprey`](https://github.com/grayslawson/osprey) | PTZ controller, RTSP/ONVIF server, browser console, and optional Assist/Survey process |
| [`pyunifiwire`](https://github.com/grayslawson/osprey/tree/main/pyunifiwire) | Zero-dependency UniFi camera wire-protocol library |
| [`raptor-optics`](https://github.com/grayslawson/raptor-vision) | Scene-understanding library and guarded Frigate config writer |
| [`kestrel`](https://github.com/grayslawson/kestrel) | AI auto-configuration sidecar for Frigate zones, masks, profiles, and event analysis |
| [`osprey-ha-apps`](https://github.com/grayslawson/osprey-ha-apps) | Home Assistant app repository for Osprey |
| [`homebrew-osprey`](https://github.com/grayslawson/homebrew-osprey) | Homebrew tap for the `osprey` diagnostics CLI |
| [`chocolatey-packages`](https://github.com/grayslawson/chocolatey-packages) | Chocolatey packages for the Windows Compose/diagnostics launcher |

## Versioning and license

Follows semver (while major version is `0`, minor bumps may change APIs; see [`CHANGELOG.md`](CHANGELOG.md)). Answers to contract questions are in [docs/contract.md](docs/contract.md). Background lives in Osprey's [Survey scene layer](https://github.com/grayslawson/osprey/blob/main/docs/survey.md#scene-layer).

MIT license. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
