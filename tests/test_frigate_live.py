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

from raptor_vision.frigate import Change, FrigateClient, ProfileChange, ProfileSettingChange, Removal, SettingChange, Writer, WriteRefused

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


def test_removal_zone_sets_profiles_and_settings_against_real_frigate(tmp_path: Path) -> None:
    assert URL
    c = FrigateClient(URL)
    if not c.version().startswith("0.18"):
        pytest.skip("profiles and runtime zone switches need Frigate 0.18+")
    w = Writer(c, allow_write=True, validate_schema=True)
    before = c.config()["cameras"][CAM]["zones"]
    # two preset zone sets, switched at runtime
    w.apply(w.plan([Change("zone", CAM, "rv_p1_drive", SQUARE, objects=("car",)),
                          Change("zone", CAM, "rv_p2_drive", SQUARE, objects=("car",))]), backup_dir=tmp_path)
    w.select_zones(CAM, on=["rv_p1_drive"], off=["rv_p2_drive"])
    assert c.zone_states(CAM)["rv_p2_drive"] is False and c.zone_states(CAM)["rv_p1_drive"] is True
    w.select_zones(CAM, on=["rv_p2_drive"], off=["rv_p1_drive"])
    assert c.zone_states(CAM)["rv_p1_drive"] is False and c.zone_states(CAM)["rv_p2_drive"] is True
    with pytest.raises(WriteRefused, match="not ours or locked"):
        w.select_zones(CAM, off=["porch_locked"])
    # a profile overriding one of our base zones, activated and deactivated
    big = Change("zone", CAM, "rv_p1_drive", ((0.0, 0.0), (0.9, 0.0), (0.9, 0.9)), objects=("person",))
    pres = w.apply(w.plan([ProfileChange("rv_night", "Night", (big,))]), backup_dir=tmp_path)
    assert "rv_night" in {p["name"] for p in c.profiles()["profiles"]}
    assert w.activate_profile("rv_night") is None and c.active_profile() == "rv_night"
    assert w.activate_profile(None) == "rv_night" and c.active_profile() is None
    assert w.rollback(pres.handle)
    assert "rv_night" not in {p["name"] for p in c.profiles()["profiles"]}
    # removal of our own zones; the foreign one is refused
    with pytest.raises(WriteRefused, match=r"never (modified|removed)"):
        w.plan([Removal("zone", CAM, "porch_locked")])
    w.apply(w.plan([Removal("zone", CAM, "rv_p1_drive"), Removal("zone", CAM, "rv_p2_drive")]), backup_dir=tmp_path)
    assert c.config()["cameras"][CAM]["zones"] == before


def test_settings_against_real_frigate(tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    assert URL
    c = FrigateClient(URL)
    w = Writer(c, allow_write=True)
    old = c.config()["cameras"][CAM]["objects"]["filters"]["car"]["min_score"]
    new = 0.61 if old != 0.61 else 0.62
    res = w.apply(w.plan([SettingChange(CAM, ("objects", "filters", "car"), {"min_score": new})]), backup_dir=tmp_path)
    assert c.config()["cameras"][CAM]["objects"]["filters"]["car"]["min_score"] == new
    assert w.rollback(res.handle)
    assert c.config()["cameras"][CAM]["objects"]["filters"]["car"]["min_score"] == old


def test_profile_settings_and_record_against_real_frigate(tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    assert URL
    c = FrigateClient(URL)
    if not c.version().startswith("0.18"):
        pytest.skip("profiles need Frigate 0.18+")
    w = Writer(c, allow_write=True, validate_schema=True)
    res = w.apply(w.plan([ProfileChange("rv_trip", "Trip"),
                          ProfileSettingChange(CAM, "rv_trip", ("review", "alerts"), {"labels": ["person"]}),
                          ProfileSettingChange(CAM, "rv_trip", ("notifications",), {"enabled": True})]), backup_dir=tmp_path)
    prof = c.config()["cameras"][CAM]["profiles"]["rv_trip"]
    assert prof["review"]["alerts"]["labels"] == ["person"] and prof["notifications"]["enabled"] is True
    assert w.rollback(res.handle)
    assert "rv_trip" not in {p["name"] for p in c.profiles()["profiles"]}
    r = w.apply(w.plan([SettingChange(CAM, ("record",), {"continuous": {"days": 2}})]), backup_dir=tmp_path)
    assert c.config()["cameras"][CAM]["record"]["continuous"]["days"] == 2
    assert w.rollback(r.handle)


def test_setting_rollback_leaves_no_empty_node_against_real_frigate(tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    import yaml

    assert URL
    c = FrigateClient(URL)
    w = Writer(c, allow_write=True)
    res = w.apply(w.plan([SettingChange(CAM, ("review", "alerts"), {"labels": ["person"]})]), backup_dir=tmp_path)
    assert c.config()["cameras"][CAM]["review"]["alerts"]["labels"] == ["person"]
    assert w.rollback(res.handle)
    cam = yaml.safe_load(c.raw_config())["cameras"][CAM]
    assert "alerts" not in (cam.get("review") or {}), cam.get("review")
