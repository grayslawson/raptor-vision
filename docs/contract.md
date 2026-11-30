# Scene layer contract: answers to the open questions

These were left open when the scene layer was extracted (November 2026). Each is now fixed in code and tested, or marked as an owner decision.

1. **Does the labeller raise?** By default it never raises on a model failure: it returns the rules floor (tile mode) or an empty
   list (whole-frame chat mode). `Labeller(..., strict=True)` raises `ProviderError` when the model failed (every model in the
   fallback chain, or most tiles). Kestrel, which has no rules floor, passes `rules_floor=False, strict=True`. Bad *input*
   (unknown labels, malformed config) always raises `ValueError`.
2. **Defaults of `mode` and `send_frames`.** The library default is `mode="rules"`, `send_frames=False` (no picture ever leaves
   the machine unless a caller turns it on, and the provider must also set `allow_frames`). Kestrel sets `mode="model"`,
   `send_frames=True` in its own config; this is a product choice, not a library one.
3. **Provider key `private`.** Supported (`ProviderConfig.private`, default `False`). It is metadata for the caller: the library
   does not route on it. A caller that must keep indoor pictures private checks it before sending.
4. **`building` vs `wall_eaves`.** One label. `wall_eaves` is an alias of `building` (`labels.ALIASES`, `labels.canonical`).
   Both are accepted in input; passing both in one `labels=` list is an error.
5. **Frigate zones and masks.** They stay above the scene layer: `Region` knows nothing about Frigate. Callers turn regions into
   `frigate.Change` objects and the guarded `Writer` applies them.
6. **`Frame.kind`.** `day` or `night` only. Frame is a plain dataclass and does not validate; a caller with a third state (dusk,
   IR) maps it to one of the two. **Owner decision if wanted:** widen the `Kind` literal in a later minor version.

Pixel coordinates on images of 1000 px or less look like per-mille, so `auto` guesses per-mille there. The caller who knows its model sends pixels settles it: `Labeller(..., coords="pixels")` or `parse_regions(..., coords="pixels")` (and `"permille"` to force the other reading).
