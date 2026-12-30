# Shared pieces for Osprey, Kestrel and other products

One public API per concern, so a product does not keep its own copy. Everything here is stdlib only (Pillow for pictures)
unless it names an extra. Import from the submodule; names below are stable within 0.x minors (additive changes only).

| Need | Use |
|---|---|
| Talk to Frigate (read) | `raptor_optics.frigate.FrigateClient`: `get`, `json`, `version`, `config`, `raw_config`, `schema`, `latest`, `recording_snapshot`, `events`, `profiles`, `active_profile`, `zone_states` |
| One error class | `frigate.FrigateError` (`WriteRefused` is a subclass). Subclass the client, never a second error class. |
| Version gate | `frigate.SUPPORTED_VERSIONS`, `minor_of("0.18.3-x") -> "0.18"`, `is_supported(version, supported=...)` |
| Validate against Frigate's schema | `schema.validate_fragment(client.schema(), path, value) -> list[str]` (extra `[validate]`), or `Writer(..., validate_schema=True)` |
| One diff and one writer | `frigate.Writer.plan(...).diff`; do not render a second diff |
| Remove what we made | `Writer.plan([Removal(kind, camera, name)])` (prefix-owned items only) |
| Non-geometry settings | `SettingChange(camera, path, values)` (allowlisted, hand-set keys refused; needs `[yaml]`) |
| Home/away/night profiles | `ProfileChange`, `Writer.activate_profile(name\|None)` |
| Per-PTZ-preset zone sets | `Writer.select_zones(camera, on, off)` (runtime switch, not Profiles; see docs/frigate-writer.md) |
| Provider refusal / cooldown errors | `providers.ProviderAuthError(status_code)`, `providers.ProviderCooldownError(reason, retry_after)` (subclasses of `ProviderError`) |
| Map storage | `mapstore.MapStore(root, keep=4)`: `put(camera, kind, body, files)`, `latest(camera, kind)`, `read_file(map, name)`; `mapstore.safe_name(s)` for path segments |

## Frigate reads

```python
from raptor_optics.frigate import FrigateClient
c = FrigateClient("http://frigate:5000", token_file="/run/secrets/frigate-token")
c.events("front", limit=500, after=time.time() - 7 * 86400, label="person")   # list of event dicts, never None
jpeg = c.latest("front", height=720)
```

`events` returns Frigate's rows unchanged (newest first); rows that are not objects are dropped. Camera names are checked
(`ValueError` on anything that is not a plain Frigate name) before they go into a URL.

## Dropped designs

The 2026-11 bake-off (`bakeoff-2026-11.md`) measured three drawing designs against whole-frame chat polygons. They lost and are
**dropped, not planned**: segmenter draws + AI names (`seg_*`), chat draws + decider checks (`chk_*`), finer 2x2 grid at disagreeing
tiles (`dec2_*`). A shared "frame source" interface is also dropped: each product fetches its own frames
(`FrigateClient.latest` and `recording_snapshot` cover the Frigate case). `Frame.kind` stays `day`|`night`. The 2-of-3 vote
(`Labeller(vote=...)`) stays as an optional trial, off by default.

Single-consumer and zero-consumer modules were trimmed out of the shared core: Kestrel's `segment`, `refine`, `entry`, and `owl`
moved to Kestrel; Osprey's `interest` and `heat` moved to Osprey; and the unused `cli`, `__main__`, and `telemetry` modules were
removed.
