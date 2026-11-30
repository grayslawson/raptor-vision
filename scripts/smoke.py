"""Smoke test for an INSTALLED raptor-vision (wheel in a clean venv): the README quick start without a network."""

import io
import tempfile
import time

from PIL import Image

import raptor_vision as rv

img = Image.new("RGB", (320, 240), (90, 170, 240))
buf = io.BytesIO()
img.save(buf, "JPEG")
frame = rv.Frame(buf.getvalue(), 320, 240, "day", time.time())
task = rv.parse_task("smoke", {"mode": "rules"})
regions = rv.Labeller(task, None).label(frame)
assert regions and all(isinstance(r, rv.Region) for r in regions), regions
with tempfile.TemporaryDirectory() as d:
    store = rv.MapStore(d)
    assert store is not None
assert rv.interest("door", 0.5, None, False) >= 0
w = rv.Writer(rv.FrigateClient("http://127.0.0.1:9"))
assert not w.allow_write
print("raptor_vision", rv.__version__, "smoke ok:", len(regions), "regions")
