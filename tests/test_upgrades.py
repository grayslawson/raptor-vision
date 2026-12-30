# ruff: noqa: F811
"""Tests for v0.4.x capability and performance upgrades."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from raptor_vision import cli
from raptor_vision import label as label_mod
from raptor_vision.frigate import Change, FrigateClient, Writer, WriteRefused
from raptor_vision.label import Labeller
from raptor_vision.providers import ModelReply, ResponseCache, build_provider, parse_provider
from raptor_vision.tasks import TaskConfig, parse_task
from raptor_vision.types import Frame

from .conftest import CHAT_REGIONS, Stub, chat, choice, frame, rect
from .test_frigate import SQUARE, no_settle, writes  # noqa: F401
from .test_frigate import stub as frigate_stub  # noqa: F401


def _provider(s: Stub, kind: str = "chat", **raw: Any) -> Any:
    path = "/chat/completions" if kind == "chat" else "/decisions"
    return build_provider("p", parse_provider("p", {"kind": kind, "base_url": s.url, "path": path, "allow_frames": True, **raw}))


def _jpeg(w: int, h: int, color: tuple[int, int, int] = (100, 140, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _decode_uri(uri: str) -> bytes:
    return base64.b64decode(uri.split(",", 1)[1])


# ------------------------------------------------------------------ 1. Native full-res tile cropping
def test_tiles_crop_from_native_resolution_before_shrink(stub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    shrink_calls = 0
    real_shrink = label_mod.shrink

    def count_shrink(jpeg: bytes, max_side: int = 1024) -> bytes:
        nonlocal shrink_calls
        shrink_calls += 1
        return real_shrink(jpeg, max_side)

    monkeypatch.setattr(label_mod, "shrink", count_shrink)

    # 1920x1080 split into 2x2 -> each native crop is 960x540 (short side >= MIN_TILE_W=512).
    # Previously shrinking to 1024x576 first would have yielded 512x288 crops upscaled blurrily.
    hd = Frame(_jpeg(1920, 1080), 1920, 1080, "day", 0.0)
    s: Stub = stub(lambda req: (200, choice("sky", 0.9)))
    task = TaskConfig(mode="model", provider="p", model="m1", send_frames=True)
    Labeller(task, _provider(s, "decisions"), grid=(2, 2), rules_floor=False).label(hd)

    assert shrink_calls == 0
    assert len(s.calls) == 4
    sent = _decode_uri(s.calls[0]["state"][1]["image_url"]["url"])
    with Image.open(io.BytesIO(sent)) as img:
        assert img.size == (960, 540)


def test_tiles_preserve_native_detail_in_upscaled_8x6_crop(stub: Any) -> None:
    # Draw sharp vertical 1px stripes at native 1920x1080 (period 2px) -> preserved in crop,
    # would vanish/blur if shrunk to 1024 first. Use 4K (3840x2160) 8x6 -> 480x360 crops.
    im = Image.new("RGB", (3840, 2160), (120, 120, 120))
    # Distinct bright red square inside top-left tile (480x360)
    patch = Image.new("RGB", (20, 20), (255, 0, 0))
    im.paste(patch, (100, 100))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=95)
    f4k = Frame(buf.getvalue(), 3840, 2160, "day", 0.0)

    s: Stub = stub(lambda req: (200, choice("building", 0.9)))
    task = TaskConfig(mode="model", provider="p", model="m1", send_frames=True)
    Labeller(task, _provider(s, "decisions"), grid=(8, 6), rules_floor=False).label(f4k)

    # Find tile 0 (top-left) by checking for red patch; threads may reorder s.calls.
    found_red = False
    for call in s.calls:
        raw = _decode_uri(call["state"][1]["image_url"]["url"])
        with Image.open(io.BytesIO(raw)) as tile:
            assert min(tile.size) == label_mod.MIN_TILE_W
            r, g, b = tile.getpixel((round(110 / 480 * tile.width), round(110 / 360 * tile.height)))
            if r > 200 and g < 60 and b < 60:
                found_red = True
                break
    assert found_red


# ------------------------------------------------------------------ 2. Shrink once & accurate vote source
def test_whole_shrinks_once_for_fallback_and_vote(stub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real_shrink = label_mod.shrink

    def counting(jpeg: bytes, max_side: int = 1024) -> bytes:
        nonlocal calls
        calls += 1
        return real_shrink(jpeg, max_side)

    monkeypatch.setattr(label_mod, "shrink", counting)
    sky = {"regions": [{"label": "sky", "polygon": rect(0, 0, 1, 0.4), "confidence": 0.9}]}
    big = Frame(_jpeg(1600, 900), 1600, 900, "day", 0.0)

    # Fallback chain of 3 models
    s: Stub = stub(lambda req: (200, chat(sky)) if req["model"] == "m3" else (500, {}))
    task = parse_task(
        "t",
        {"mode": "model", "provider": "p", "model": "m1", "send_frames": True, "min_confidence": 0.3,
         "fallback": [{"model": "m2"}, {"model": "m3"}]},
    )
    out = Labeller(task, _provider(s)).label(big)
    assert [r.label for r in out] == ["sky"]
    assert calls == 1

    # Vote across 3 models where m2 returns empty regions
    calls = 0
    def vote_reply(req: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if req["model"] == "m2":
            return (200, chat({"regions": []}))
        if req["model"] == "m4":
            return (500, {})
        return (200, chat(sky))

    s2: Stub = stub(vote_reply)
    out2 = Labeller(task, _provider(s2), vote=("m1", "m2", "m3", "m4")).label(big)
    assert calls == 1
    assert out2 and out2[0].source == "vote:m1+m3"


# ------------------------------------------------------------------ 3. Optional response cache
def test_response_cache_in_memory_and_off_by_default(stub: Any) -> None:
    s: Stub = stub(lambda req: (200, chat(CHAT_REGIONS)))
    task = TaskConfig(mode="model", provider="p", model="m1", send_frames=True, min_confidence=0.3)

    # Off by default
    p = _provider(s)
    Labeller(task, p).label(frame(), labels=("sky", "driveway"))
    Labeller(task, p).label(frame(), labels=("sky", "driveway"))
    assert len(s.calls) == 2

    # In-memory cache enabled
    logs: list[dict[str, Any]] = []
    cached = Labeller(task, p, cache=True, log=logs.append)
    r1 = cached.label(frame(), labels=("sky", "driveway"), context="ctx1")
    r2 = cached.label(frame(), labels=("sky", "driveway"), context="ctx1")
    assert len(s.calls) == 3  # only +1 HTTP call
    assert [r.label for r in r1] == [r.label for r in r2]
    assert logs[-1].get("cached") is True

    # Different context misses cache
    cached.label(frame(), labels=("sky", "driveway"), context="ctx2")
    assert len(s.calls) == 4


def test_response_cache_disk_persists_and_handles_corrupt_and_failures(stub: Any, tmp_path: Path) -> None:
    fail = [True]

    def handler(req: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if fail[0]:
            return (500, {"error": "down"})
        return (200, chat(CHAT_REGIONS))

    s: Stub = stub(handler)
    task = TaskConfig(mode="model", provider="p", model="m1", send_frames=True, min_confidence=0.3)
    p = _provider(s)

    # Failures are not cached
    assert Labeller(task, p, cache_dir=tmp_path).label(frame(), labels=("sky",)) == []
    assert list(tmp_path.glob("*.json")) == []

    fail[0] = False
    p2 = _provider(s)  # fresh provider (p is cooling down after the 500)
    r1 = Labeller(task, p2, cache_dir=tmp_path).label(frame(), labels=("sky",))
    assert r1 and len(s.calls) == 2
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1

    # Fresh Labeller hits disk cache
    r2 = Labeller(task, p2, cache_dir=tmp_path).label(frame(), labels=("sky",))
    assert [r.label for r in r2] == [r.label for r in r1]
    assert len(s.calls) == 2

    # Corrupt cache file falls back cleanly to live call and heals
    files[0].write_text("{not valid json", encoding="utf-8")
    r3 = Labeller(task, p2, cache_dir=tmp_path).label(frame(), labels=("sky",))
    assert [r.label for r in r3] == [r.label for r in r1]
    assert len(s.calls) == 3

    # Cache key helper sanity
    k1 = ResponseCache.key("m1", b"img", ("sky",), "c")
    k2 = ResponseCache.key("m2", b"img", ("sky",), "c")
    assert k1 != k2 and len(k1) == 64
    rc = ResponseCache(tmp_path)
    rc.put(k1, ModelReply({"regions": []}, 1.0, 10, 5, 0.01, "m1"))
    got = rc.get(k1)
    assert got is not None and got.model == "m1" and got.tokens_in == 10


def test_response_cache_works_for_tiles(stub: Any, tmp_path: Path) -> None:
    s: Stub = stub(lambda req: (200, choice("street", 0.9)))
    task = TaskConfig(mode="model", provider="p", model="m1", send_frames=True)
    p = _provider(s, "decisions")
    Labeller(task, p, grid=(2, 1), rules_floor=False, cache_dir=tmp_path).label(frame())
    assert len(s.calls) == 2
    Labeller(task, p, grid=(2, 1), rules_floor=False, cache_dir=tmp_path).label(frame())
    assert len(s.calls) == 2  # both tiles served from disk cache


# ------------------------------------------------------------------ 4. Pre-fetched schema, fractional after, zone_states guard
def test_writer_uses_prefetched_schema_without_fetching(frigate_stub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("jsonschema")
    _, c = frigate_stub
    schema = {
        "$defs": {"Z": {"type": "object", "properties": {"coordinates": {"type": "string"}, "enabled": {"type": "string"}}}},
        "type": "object",
        "properties": {"cameras": {"type": "object", "additionalProperties": {
            "type": "object", "properties": {"zones": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Z"}}}}}},
    }

    def fail_schema() -> dict[str, Any]:
        raise AssertionError("client.schema() must not be called when pre-fetched schema is supplied")

    monkeypatch.setattr(c, "schema", fail_schema)
    with pytest.raises(WriteRefused, match=r"schema says: .*not of type"):
        Writer(c, validate_schema=True, schema=schema).plan([Change("zone", "front", "rv_z", SQUARE)])


def test_events_formats_fractional_after_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    c = FrigateClient("http://127.0.0.1:9")
    seen: list[dict[str, Any]] = []

    def fake_json(path: str, **params: Any) -> Any:
        seen.append({"path": path, **params})
        return []

    monkeypatch.setattr(c, "json", fake_json)
    c.events("front", after=1700000000.123)
    c.events("front", after=1700000000.500)
    c.events("front", after=1700000000.0)
    c.events("front", after=0.0)
    c.events("front", after=None)

    assert [s["after"] for s in seen] == ["1700000000.123", "1700000000.5", "1700000000", "0", None]


def test_zone_states_validates_camera_and_guards_non_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    c = FrigateClient("http://127.0.0.1:9")
    with pytest.raises(ValueError, match="bad camera name"):
        c.zone_states("../etc/passwd")

    for bad_cfg in ({}, {"cameras": None}, {"cameras": []}, {"cameras": {"front": "oops"}}, {"cameras": {"front": {"zones": []}}}):
        monkeypatch.setattr(c, "config", lambda cfg=bad_cfg: cfg)
        assert c.zone_states("front") == {}


# ------------------------------------------------------------------ 5. float32 normalization in segment.py
def test_segment_uses_float32_constants() -> None:
    np = pytest.importorskip("numpy")
    from raptor_vision import segment

    assert segment._MEAN.dtype == np.float32
    assert segment._STD.dtype == np.float32
    assert segment._SCALE.dtype == np.float32


# ------------------------------------------------------------------ 6. Stdlib CLI
def test_cli_doctor(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["core"]["pillow"]["available"] is True
    assert set(data["extras"]) >= {"segment", "validate", "yaml", "entry"}

    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "core.pillow: ok" in out


def test_cli_label_rules_and_chat(tmp_path: Path, stub: Any, capsys: pytest.CaptureFixture[str]) -> None:
    img_path = tmp_path / "sky.png"
    Image.new("RGB", (128, 96), (100, 140, 200)).save(img_path, "PNG")

    assert cli.main(["label", str(img_path), "--json"]) == 0
    regions = json.loads(capsys.readouterr().out)
    assert regions and regions[0]["label"] == "sky" and regions[0]["source"] == "rules"

    s: Stub = stub(lambda req: (200, chat(CHAT_REGIONS)))
    cache_dir = tmp_path / "cache"
    args = [
        "label", str(img_path),
        "--provider-kind", "chat",
        "--base-url", s.url,
        "--model", "m1",
        "--min-confidence", "0.3",
        "--labels", "sky,driveway",
        "--cache-dir", str(cache_dir),
        "--json",
    ]
    assert cli.main(args) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert [r["label"] for r in out1] == ["sky", "driveway"]
    assert len(s.calls) == 1

    # Second run hits disk cache
    assert cli.main(args) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
    assert len(s.calls) == 1

    # Error cases
    assert cli.main(["label", str(tmp_path / "missing.jpg")]) == 2
    assert cli.main(["label", str(img_path), "--provider-kind", "chat"]) == 2
    assert cli.main(["label", str(img_path), "--grid", "bad"]) == 2


def test_cli_plan_dry_run(frigate_stub: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    st, c = frigate_stub
    changes_file = tmp_path / "changes.json"
    changes_file.write_text(
        json.dumps([
            {"type": "zone", "camera": "front", "name": "rv_drive", "coordinates": [list(p) for p in SQUARE], "objects": ["car"]}
        ]),
        encoding="utf-8",
    )
    assert cli.main(["plan", "--frigate-url", c.base, "--changes", str(changes_file), "--dry-run", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True and "+ zone front/rv_drive" in payload["diff"]
    assert writes(st) == []

    # Invalid/missing file
    assert cli.main(["plan", "--frigate-url", c.base, "--changes", str(tmp_path / "none.json"), "--dry-run"]) == 2


def test_python_m_raptor_vision_doctor() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "raptor_vision", "doctor", "--json"],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src")},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["ok"] is True
