# The Frigate writer

`raptor_vision.frigate` changes Frigate zones and masks safely. Kestrel uses it when it is installed. An Osprey-only
install uses it to write the PTZ camera's zones after the owner approves them in the console. Nobody copies or pastes
config.

## One writer per Frigate

Only one program may write to a given Frigate: Kestrel if you run it, otherwise Osprey. If both run, Osprey hands its
zone proposals to Kestrel and does not write. Two writers would each plan against a config the other is about to change.
The writer refuses a stale plan, so a collision is safe but wasteful. Inside one process, a lock keeps two `Writer`s for
the same Frigate address from interleaving.

## What it does

1. `plan(changes)` reads the live config and builds a diff and the exact API calls. It changes nothing.
2. `apply(plan, approved_by=..., backup_dir=...)` writes the old config to a new timestamped file (never overwritten),
   checks the config has not changed since the plan, sends the change, reads it back, and returns a `RollbackHandle`.
   If Frigate rejects the change or the read-back differs, it rolls back by itself and raises.
3. `rollback(handle)` undoes the change through the API and verifies. If that fails it puts the backup file back with
   `/api/config/save` (saved to disk; use `restart=True` to restart Frigate so it takes effect).

The handle converts to JSON (`to_json`, `from_json`) so you can store it. A `.handle.json` file is also written next to
each backup.

## Safety rules

- **Read-only by default.** Writing needs `Writer(..., allow_write=True)`. `FrigateClient` has no public write method.
- **Version gate.** Frigate's version must be in `supported` (default `0.18`, `0.17`: current stable and the one
  before). Anything else is refused. Masks are only written on 0.18 and later (earlier versions have unnamed masks);
  zones work on both.
- **Locked items are never touched.** An item is locked if its id ends in `_locked`, or its friendly name contains
  `[locked]` (any case), or the caller passes `locked=("front", "front/rv_gate")` (a camera, or camera/item).
  To lock something we created, rename it or edit its friendly name in Frigate.
- **Not ours means hands off.** We create items whose id starts with `rv_`. An existing item without that prefix is
  only changed if the `Change` says `allow_foreign=True`. Locked still wins.
- **Privacy masks always ask.** A `Change(..., privacy=True)` puts the plan in `needs_approval`, and `apply` raises
  unless `approved_by` is given. Nothing applies a privacy mask on its own.
- **Stale plans are refused.** The plan stores a hash of Frigate's raw config. `apply` re-reads it and refuses if it
  differs. Writing needs an admin token, because the raw config is admin-only.
- **Backups first.** The raw YAML is saved before any call is made.
- **No restart.** Zones and masks go through `PUT /api/config/set` with `requires_restart: 0` and the matching
  `update_topic`, so they take effect live. The writer never restarts Frigate unless you ask in `rollback`.
- **Zone objects must be tracked.** A zone whose `objects` are not in the camera's `objects.track` is refused at plan time
  (Frigate would reject the whole config).
- **Read-back waits.** Frigate applies `/api/config/set` asynchronously (about 2 s), so read-back polls for up to
  `frigate.SETTLE` seconds (10) before it calls a mismatch. On 0.17 zones have no `enabled` field; that key is not compared.
- Changes are all or nothing: a plan with any refused change raises and no call is made.

## Frigate endpoints used (checked against the Frigate 0.18.3 source, `frigate/api/app.py`)

| Call | Used for |
|---|---|
| `GET /api/version` | version gate |
| `GET /api/config` | live config, read-back |
| `GET /api/config/raw` | backup and stale check (admin). Frigate sends the YAML as a JSON string; both forms are read |
| `GET /api/config/schema.json` | `FrigateClient.schema()`; `Writer(validate_schema=True)` checks every written fragment against it (extra `[validate]`) |
| `GET /api/events`, `/api/<cam>/latest.jpg`, `/api/<cam>/recordings/<ts>/snapshot.jpg` | `FrigateClient.events/latest/recording_snapshot` |
| `GET /api/profiles`, `/api/profile/active` | `FrigateClient.profiles/active_profile` |
| `PUT /api/camera/*/set/profile` body `{"value": name or "none"}` | `Writer.activate_profile` |
| `PUT /api/camera/<cam>/set/zone/<zone>` body `{"value": "ON"/"OFF"}` | `Writer.select_zones` |
| `PUT /api/config/set` | JSON body `{config_data, requires_restart: 0, update_topic}`. Frigate flattens it to dotted paths, edits the YAML, validates, restores the old file itself if invalid, then publishes the update. A `null` value deletes a key |
| `POST /api/config/save?save_option=saveonly` or `restart` | rollback fallback; text/plain body is the whole YAML |

Paths written: `cameras.<cam>.zones.<id>`, `cameras.<cam>.motion.mask.<id>`, `cameras.<cam>.objects.mask.<id>`
(update topics `.../zones`, `.../motion`, `.../objects`). Zone and mask fields: `coordinates` (relative
`"x,y,x,y,..."`), `enabled`, `friendly_name`, and `objects` for zones.

## Removal, settings, profiles and per-preset zone sets (0.4)

`plan()` takes a mixed list of `Change`, `Removal`, `SettingChange` and `ProfileChange`. All the rules above apply to all of them.

- **`Removal(kind, camera, name)`** deletes a zone or mask. Only ids starting with the writer's prefix (so: ones the writer created)
  can go, never locked ones, and `allow_foreign` does not apply. Removing a mask needs `approved_by` (it uncovers an area).
  Rollback restores coordinates, objects, enabled and friendly name. A name that is already gone is a no-op.
- **`SettingChange(camera, path, values)`** merges keys into one setting node. Allowed paths only: `objects.filters.<label>`,
  `review.alerts`, `review.detections`, `detect.stationary`, `audio`, `audio.filters.<label>`. A key the YAML on disk sets by hand is
  refused ("user-set, never modified"); keys that only exist as Frigate defaults can be set. Rollback deletes the keys again,
  so Frigate's default returns. Frigate may keep an empty parent node (for example `review: alerts: {}`) in the YAML afterwards; it is harmless and means the same as the default. Needs PyYAML (`raptor-vision[yaml]`) to read the raw YAML. List order
  does not count as a change for `labels`, `required_zones`, `listen`.
- Also allowed: `record` (any keys), `detect` (only `width`, `height`, `fps`) and `ffmpeg` (only `hwaccel_args`). Frigate saves these
  and applies them in memory, but the ffmpeg process only picks up size, fps and hwaccel after a restart; the writer never restarts Frigate.
- **`ProfileSettingChange(camera, profile, path, values)`** merges the same kind of setting inside a profile (`cameras.<cam>.profiles.<profile>.<path>`),
  plus `notifications` and `objects` with the single key `track` (a list; no `ffmpeg`). The profile must exist or be defined by a `ProfileChange` in the same plan.
  Rollback deletes the keys, or the camera's whole entry of a profile the plan created.
- **`Writer(validate_schema=True)`** checks every fragment against Frigate's own schema and refuses the plan with Frigate's
  message. Needs `raptor-vision[validate]`.

### What Frigate 0.18 Profiles can carry (read from the 0.18.0 source and docs)

A profile is a named set of per-camera overrides. Facts that decide the design:

- Overridable per camera: `enabled`, `audio`, `birdseye`, `detect`, `face_recognition`, `lpr`, `motion`, `notifications`,
  `objects`, `record`, `review`, `snapshots`, `zones`. The writer supports profile **zones** (`ProfileChange`).
- **Only one profile is active, for all cameras at once.** Switching clears Frigate's runtime toggles. The active name is kept in
  `/config/.profiles` and survives a restart.
- A profile zone must already exist in the camera's base zones (Frigate rejects profile-only zones at startup), and it replaces
  that zone entirely (unset fields fall back to defaults), so a `ProfileChange` carries full `Change`s.
- Profiles are therefore good for home/away/night/vacation, and **cannot carry per-PTZ-preset zone sets**: the single global
  slot is already taken by the home/away choice, and zones that exist only for one preset cannot live in a profile.

`Writer.activate_profile(name | None)` switches the global profile (it must exist) and returns the earlier one. Profiles with
`ProfileChange` define the profile and its zone overrides in one plan; an existing profile is only touched with
`allow_foreign=True` or a name that starts with the prefix. Rollback of a new profile removes its definition and the camera entries.

### Per-preset zone sets

Write every preset's zones into the base config once (`Change`, ids like `rv_<preset>_<label>`, enabled), then on preset arrival call

```python
writer.select_zones("front", on=zones_of_this_preset, off=zones_of_other_presets)
```

which uses Frigate's runtime zone switch. Nothing is saved to the YAML. Frigate forgets the switch on restart and on a
profile change, so call it again after both (Osprey does on its next preset arrival). Only zones we made, not locked, and
enabled in the config can be switched (Frigate cannot turn a zone on that is disabled in the config). On Frigate 0.17 there is
no runtime switch: plan `Change(enabled=...)` edits instead.

## Limits

- Removal only deletes items the writer made (prefix). Foreign and locked items are never removed.
- Rollback restores the fields a plan set to their earlier values. A field the plan added to an existing item (for example a
  friendly name) is not cleared; the backup file has the exact original.
- Frigate setups that keep config in git will see drift after an apply. Commit the result or use the backup to compare.
- Tests: a stub server in the normal suite, plus an opt-in integration test (`tests/test_frigate_live.py`, set
  `RV_FRIGATE_URL`) that was run against a disposable Frigate 0.18.3 container: zone add, modify, rollback, masks, privacy
  approval, locked item and untracked-object refusal. 0.17 was exercised by hand once (zones). The 0.4 additions (removal, zone switching, profiles, settings, schema validation) were run against a disposable 0.18.3 container.
