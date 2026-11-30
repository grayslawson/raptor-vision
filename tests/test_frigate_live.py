"""Opt-in: the writer against a REAL, disposable Frigate (never a live one).

    podman run -d --rm --name rv-frigate -p 5000:5000 -v $PWD/frigate-test:/config <frigate image>   # see CONTRIBUTING.md
    RV_FRIGATE_URL=http://127.0.0.1:5000 RV_FRIGATE_CAMERA=cam pytest tests/test_frigate_live.py

The Frigate needs the camera RV_FRIGATE_CAMERA tracking person and car, a zone `porch_locked`, and a writable
config. Skipped unless RV_FRIGATE_URL is set.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from raptor_vision.frigate import Change, FrigateClient, Writer, WriteRefused

URL = os.environ.get("RV_FRIGATE_URL")
CAM = os.environ.get("RV_FRIGATE_CAMERA", "cam")
pytestmark = pytest.mark.skipif(not URL, reason="RV_FRIGATE_URL not set")
SQUARE = ((0.1, 0.1), (0.5, 0.1), (0.5, 0.5), (0.1, 0.5))


def test_plan_apply_modify_rollback_against_real_frigate(tmp_path: Path) -> None:
    assert URL
    c = FrigateClient(URL)
    w = Writer(c, allow_write=True)
    before = c.config()["cameras"][CAM]["zones"]
    res = w.apply(w.plan([Change("zone", CAM, "rv_live", SQUARE, objects=("person",))]), backup_dir=tmp_path)
    assert "rv_live" in c.config()["cameras"][CAM]["zones"] and Path(res.backup_path).read_text()
    with pytest.raises(WriteRefused, match="marked locked"):
        w.plan([Change("zone", CAM, "porch_locked", SQUARE, allow_foreign=True)])
    with pytest.raises(WriteRefused, match=r"objects\.track"):
        w.plan([Change("zone", CAM, "rv_bad", SQUARE, objects=("boat",))])
    res2 = w.apply(w.plan([Change("zone", CAM, "rv_live", SQUARE, objects=("car",))]), backup_dir=tmp_path)
    assert c.config()["cameras"][CAM]["zones"]["rv_live"]["objects"] == ["car"]
    assert w.rollback(res2.handle)
    assert c.config()["cameras"][CAM]["zones"]["rv_live"]["objects"] == ["person"]
    assert w.rollback(res.handle)
    assert c.config()["cameras"][CAM]["zones"] == before


def test_masks_against_real_frigate(tmp_path: Path) -> None:
    assert URL
    c = FrigateClient(URL)
    if not c.version().startswith("0.18"):
        pytest.skip("named masks need Frigate 0.18+")
    w = Writer(c, allow_write=True)
    cam = c.config()["cameras"][CAM]
    before = (dict(cam["motion"].get("mask") or {}), dict(cam["objects"].get("mask") or {}))
    plan = w.plan([Change("motion_mask", CAM, "rv_stamp", SQUARE), Change("object_mask", CAM, "rv_sky", SQUARE, privacy=True)])
    with pytest.raises(WriteRefused, match="approval"):
        w.apply(plan, backup_dir=tmp_path)
    res = w.apply(plan, approved_by="test", backup_dir=tmp_path)
    cam = c.config()["cameras"][CAM]
    assert "rv_stamp" in cam["motion"]["mask"] and "rv_sky" in cam["objects"]["mask"]
    assert w.rollback(res.handle)
    cam = c.config()["cameras"][CAM]
    assert (dict(cam["motion"].get("mask") or {}), dict(cam["objects"].get("mask") or {})) == before
