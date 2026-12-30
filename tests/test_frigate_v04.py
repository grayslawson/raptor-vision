# ruff: noqa: F811
"""Writer 0.4: removal of our own items, runtime zone sets, profiles, settings, schema validation, shared reads."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from raptor_optics.frigate import Change, FrigateError, ProfileChange, ProfileSettingChange, Removal, SettingChange, Writer, WriteRefused

from .test_frigate import SQUARE, no_settle, stub, writes, zone  # noqa: F401  (fixtures)


def cfg_of(st: Any) -> dict[str, Any]:
    return st.cfg["cameras"]["front"]


# ------------------------------------------------------------------ removal
def test_remove_own_zone_and_roll_back(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    w = Writer(c, allow_write=True)
    w.apply(w.plan([zone(friendly_name="Drive")]), backup_dir=tmp_path)
    before = json.loads(json.dumps(st.cfg))
    plan = w.plan([Removal("zone", "front", "rv_drive")])
    assert plan.diff == "- zone front/rv_drive" and plan.needs_approval == ()
    res = w.apply(plan, backup_dir=tmp_path)
    assert "rv_drive" not in cfg_of(st)["zones"]
    assert w.rollback(res.handle)
    assert cfg_of(st)["zones"]["rv_drive"]["objects"] == ["car"] and cfg_of(st)["zones"]["rv_drive"]["friendly_name"] == "Drive"
    assert st.cfg == before


def test_removal_refuses_foreign_locked_and_missing_camera(stub: Any) -> None:
    _, c = stub
    w = Writer(c)
    with pytest.raises(WriteRefused, match="not created by us, never removed"):
        w.plan([Removal("zone", "front", "mine")])
    with pytest.raises(WriteRefused, match="marked locked"):
        w.plan([Removal("zone", "front", "porch_locked")])
    with pytest.raises(WriteRefused, match="no such camera"):
        w.plan([Removal("zone", "nope", "rv_a")])
    with pytest.raises(WriteRefused, match="never removed"):
        Writer(c, prefix="").plan([Removal("zone", "front", "mine")])
    with pytest.raises(WriteRefused, match="nothing to change"):
        w.plan([Removal("zone", "front", "rv_gone")])  # already absent


def test_removing_a_mask_needs_approval(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    w = Writer(c, allow_write=True)
    w.apply(w.plan([Change("object_mask", "front", "rv_sky", SQUARE)]), backup_dir=tmp_path)
    plan = w.plan([Removal("object_mask", "front", "rv_sky")])
    with pytest.raises(WriteRefused, match="approval required"):
        w.apply(plan, backup_dir=tmp_path)
    w.apply(plan, approved_by="owner", backup_dir=tmp_path)
    assert "rv_sky" not in cfg_of(st)["objects"]["mask"]


# ------------------------------------------------------------------ runtime zone sets
def test_select_zones_switches_ours_and_returns_earlier_states(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    w = Writer(c, allow_write=True)
    w.apply(w.plan([zone("rv_p1_drive"), zone("rv_p2_drive")]), backup_dir=tmp_path)
    prev = w.select_zones("front", on=["rv_p1_drive"], off=["rv_p2_drive"])
    assert prev == {"rv_p1_drive": True, "rv_p2_drive": True}
    assert c.zone_states("front")["rv_p2_drive"] is False and c.zone_states("front")["rv_p1_drive"] is True
    puts = [r for r in writes(st) if r[1].startswith("/api/camera/")]
    assert [(r[1], r[2]) for r in puts] == [("/api/camera/front/set/zone/rv_p2_drive", {"value": "OFF"})]  # no call for the no-op
    w.select_zones("front", on=["rv_p2_drive"], off=["rv_p1_drive"])
    assert c.zone_states("front") == {"porch_locked": True, "mine": True, "rv_p1_drive": False, "rv_p2_drive": True}


def test_select_zones_refusals(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    with pytest.raises(WriteRefused, match="read-only"):
        Writer(c).select_zones("front", on=["rv_a"])
    w = Writer(c, allow_write=True)
    for names, why in ((["mine"], "not ours"), (["porch_locked"], "not ours or locked"), (["rv_none"], "no such zone")):
        with pytest.raises(WriteRefused, match=why):
            w.select_zones("front", off=names)
    with pytest.raises(WriteRefused, match="both on and off"):
        w.select_zones("front", on=["rv_a"], off=["rv_a"])
    st.cfg["cameras"]["front"]["zones"]["rv_off"] = {"coordinates": "0,0,1,0,1,1", "enabled": False, "enabled_in_config": False}
    with pytest.raises(WriteRefused, match="disabled in the config"):
        w.select_zones("front", on=["rv_off"])
    st.version = "0.17.1"
    with pytest.raises(WriteRefused, match=r"needs Frigate 0\.18"):
        w.select_zones("front", off=["rv_off"])
    assert writes(st) == []


def test_select_zones_failed_readback_restores(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    w = Writer(c, allow_write=True)
    w.apply(w.plan([zone()]), backup_dir=tmp_path)
    st.drop_after_set = True
    with pytest.raises(FrigateError, match="read-back mismatch"):
        w.select_zones("front", off=["rv_drive"])
    st.drop_after_set = False
    st.fail_set = True
    with pytest.raises(FrigateError, match="zone switch failed"):
        w.select_zones("front", off=["rv_drive"])


# ------------------------------------------------------------------ profiles
def test_profile_with_zone_override_and_activation(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    w = Writer(c, allow_write=True)
    w.apply(w.plan([zone()]), backup_dir=tmp_path)
    night = Change("zone", "front", "rv_drive", ((0.2, 0.2), (0.6, 0.2), (0.6, 0.6)), objects=("person",))
    plan = w.plan([ProfileChange("night", "Night", (night,), allow_foreign=True)])
    assert "+ profile night" in plan.diff and "+ profile-zone front/rv_drive in profile night" in plan.diff
    assert plan.calls[0].body["config_data"]["cameras"]["front"]["profiles"]["night"]["zones"]["rv_drive"]["objects"] == ["person"]
    assert "update_topic" not in plan.calls[0].body
    res = w.apply(plan, backup_dir=tmp_path)
    assert st.cfg["profiles"]["night"]["friendly_name"] == "Night"
    assert w.activate_profile("night") is None and st.active_profile == "night"
    assert w.activate_profile("night") == "night"  # no-op
    assert w.activate_profile(None) == "night" and st.active_profile is None
    assert w.rollback(res.handle)
    assert "night" not in st.cfg["profiles"] and "night" not in cfg_of(st).get("profiles", {})


def test_profile_rules(stub: Any, tmp_path: Path) -> None:
    st, c = stub
    w = Writer(c, allow_write=True)
    with pytest.raises(WriteRefused, match="only lets a profile override a zone that exists"):
        w.plan([ProfileChange("away", "Away", (zone("rv_new"),), allow_foreign=True)])
    with pytest.raises(WriteRefused, match=r"marked locked|locked"):
        w.plan([ProfileChange("away", "Away", (zone("porch_locked"),))])
    with pytest.raises(WriteRefused, match="not created by us"):
        w.plan([ProfileChange("away", "Away", (zone("mine"),))])
    with pytest.raises(WriteRefused, match="bad name"):
        w.plan([ProfileChange("a b", "x")])
    st.cfg["profiles"] = {"home": {"friendly_name": "Home"}}
    with pytest.raises(WriteRefused, match="not created by us"):
        w.plan([ProfileChange("home", "House")])
    w.plan([ProfileChange("home", "House", allow_foreign=True)])
    with pytest.raises(WriteRefused, match="not defined in Frigate"):
        w.activate_profile("nope")
    st.version = "0.17.1"
    with pytest.raises(WriteRefused, match=r"profiles need Frigate 0\.18"):
        w.plan([ProfileChange("rv_x", "X")])
    with pytest.raises(WriteRefused, match=r"profiles need Frigate 0\.18"):
        w.activate_profile("home")


def test_activate_profile_readback_failure_restores(stub: Any) -> None:
    st, c = stub
    st.cfg["profiles"] = {"home": {"friendly_name": "Home"}}
    w = Writer(c, allow_write=True)
    st.drop_after_set = True  # the stub ignores zone sets; profile sets are honoured, so fail them instead
    st.fail_set = True
    with pytest.raises(FrigateError):
        w.activate_profile("home")
    assert st.active_profile is None


# ------------------------------------------------------------------ settings
def seed_settings(st: Any) -> None:
    st.cfg["cameras"]["front"]["objects"]["filters"] = {"car": {"min_score": 0.5, "threshold": 0.7}}
    st.cfg["cameras"]["front"]["review"] = {"alerts": {"labels": ["person", "car"]}}
    st.defaults = {("cameras", "front", "objects", "filters", "car", "min_score"): 0.5,
                   ("cameras", "front", "review", "alerts", "labels"): ["person", "car"]}
    st.raw_text = json.dumps({"cameras": {"front": {"objects": {"filters": {"car": {"threshold": 0.7}}}}}})  # threshold was hand-written


def test_setting_merges_checks_hand_set_keys_and_rolls_back(stub: Any, tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    seed_settings(st)
    w = Writer(c, allow_write=True)
    with pytest.raises(WriteRefused, match="threshold user-set, never modified"):
        w.plan([SettingChange("front", ("objects", "filters", "car"), {"min_score": 0.65, "threshold": 0.8})])
    plan = w.plan([SettingChange("front", ("objects", "filters", "car"), {"min_score": 0.65}),
                   SettingChange("front", ("review", "alerts"), {"labels": ["car", "person"], "required_zones": ["rv_drive"]})])
    assert "~ setting front/objects.filters.car: min_score: 0.5 -> 0.65" in plan.diff
    assert "labels" not in plan.diff.split("review.alerts")[1].split(";")[0]  # same set, other order: not a change
    assert {c_.body["update_topic"] for c_ in plan.calls} == {"config/cameras/front/objects", "config/cameras/front/review"}
    # a node the YAML never had is deleted whole; car.threshold is hand-set, so car keeps keys only
    undo = {c_.body["update_topic"]: c_.body["config_data"] for c_ in plan.inverse}
    assert undo["config/cameras/front/review"] == {"cameras": {"front": {"review": {"alerts": None}}}}
    assert undo["config/cameras/front/objects"]["cameras"]["front"]["objects"]["filters"]["car"] == {"min_score": None}
    res = w.apply(plan, backup_dir=tmp_path)
    assert cfg_of(st)["objects"]["filters"]["car"] == {"min_score": 0.65, "threshold": 0.7}  # merged, threshold untouched
    assert cfg_of(st)["review"]["alerts"]["required_zones"] == ["rv_drive"]
    assert w.rollback(res.handle)
    assert cfg_of(st)["objects"]["filters"]["car"]["min_score"] == 0.5 and "required_zones" not in cfg_of(st)["review"]["alerts"]


def test_setting_refusals(stub: Any) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    seed_settings(st)
    w = Writer(c)
    for path in (("motion",), ("objects", "filters"), ("zones", "a"), ("objects", "filters", "bad label")):
        with pytest.raises(WriteRefused, match="not an allowed setting path"):
            w.plan([SettingChange("front", path, {"x": 1})])
    with pytest.raises(WriteRefused, match="no values"):
        w.plan([SettingChange("front", ("audio",), {})])
    with pytest.raises(WriteRefused, match="no such camera"):
        w.plan([SettingChange("nope", ("audio",), {"enabled": True})])
    st.raw_forbidden = True
    with pytest.raises(WriteRefused, match="raw config unreadable"):
        w.plan([SettingChange("front", ("audio",), {"enabled": True})])


# ------------------------------------------------------------------ schema validation
def test_plan_validates_against_frigate_schema(stub: Any) -> None:
    pytest.importorskip("jsonschema")
    st, c = stub
    zone_s = {"type": "object", "properties": {"coordinates": {"type": "string"}, "enabled": {"type": "string"}}}
    st.schema = {"$defs": {"Z": zone_s}, "type": "object", "properties": {"cameras": {"type": "object", "additionalProperties": {
        "type": "object", "properties": {"zones": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Z"}}}}}}}
    with pytest.raises(WriteRefused, match=r"schema says: .*not of type"):
        Writer(c, validate_schema=True).plan([zone()])
    Writer(c).plan([zone()])  # off by default


# ------------------------------------------------------------------ record / detect / ffmpeg settings, profile settings
def test_record_detect_ffmpeg_settings(stub: Any, tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    st.raw_text = json.dumps({"cameras": {"front": {"record": {"enabled": True}}}})  # record.enabled was hand-written
    st.cfg["cameras"]["front"].update({"record": {"enabled": True, "continuous": {"days": 0}}, "detect": {"width": 640, "fps": 5},
                                       "ffmpeg": {"hwaccel_args": "auto", "input_args": "x"}})
    w = Writer(c, allow_write=True)
    with pytest.raises(WriteRefused, match="enabled user-set"):
        w.plan([SettingChange("front", ("record",), {"enabled": False})])
    for path, values in ((("detect",), {"enabled": False}), (("ffmpeg",), {"input_args": "y"}), (("detect",), {"width": 1, "x": 1})):
        with pytest.raises(WriteRefused, match="not an allowed setting path"):
            w.plan([SettingChange("front", path, values)])
    plan = w.plan([SettingChange("front", ("record",), {"continuous": {"days": 3}}),
                   SettingChange("front", ("detect",), {"width": 1280, "fps": 10}),
                   SettingChange("front", ("ffmpeg",), {"hwaccel_args": "preset-vaapi"})])
    assert {c_.body["update_topic"] for c_ in plan.calls} == {f"config/cameras/front/{n}" for n in ("record", "detect", "ffmpeg")}
    w.apply(plan, backup_dir=tmp_path)
    assert cfg_of(st)["detect"] == {"width": 1280, "fps": 10} and cfg_of(st)["ffmpeg"]["hwaccel_args"] == "preset-vaapi"


def test_profile_settings(stub: Any, tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    st.cfg["profiles"] = {"home": {"friendly_name": "Home"}}
    w = Writer(c, allow_write=True)
    vals = {"labels": ["person"], "required_zones": ["rv_drive"]}
    with pytest.raises(WriteRefused, match="no such profile"):
        w.plan([ProfileSettingChange("front", "away", ("review", "alerts"), vals)])
    with pytest.raises(WriteRefused, match="not an allowed profile setting path"):
        w.plan([ProfileSettingChange("front", "home", ("ffmpeg",), {"hwaccel_args": "x"})])
    with pytest.raises(WriteRefused, match="not an allowed profile setting path"):
        w.plan([ProfileSettingChange("front", "home", ("objects",), {"mask": {}})])
    plan = w.plan([ProfileSettingChange("front", "home", ("review", "alerts"), vals),
                   ProfileSettingChange("front", "home", ("notifications",), {"enabled": True}),
                   ProfileSettingChange("front", "home", ("objects",), {"track": ["person", "car"]})])
    assert plan.diff.count("profile-setting") == 3 and "update_topic" not in plan.calls[0].body
    res = w.apply(plan, backup_dir=tmp_path)
    assert cfg_of(st)["profiles"]["home"]["review"]["alerts"]["labels"] == ["person"]
    assert cfg_of(st)["profiles"]["home"]["notifications"]["enabled"] is True
    assert cfg_of(st)["profiles"]["home"]["objects"]["track"] == ["person", "car"]
    assert w.rollback(res.handle)
    assert "labels" not in cfg_of(st)["profiles"]["home"].get("review", {}).get("alerts", {})


def test_profile_settings_in_a_new_profile_roll_back_whole(stub: Any, tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    w = Writer(c, allow_write=True)
    res = w.apply(w.plan([ProfileSettingChange("front", "rv_away", ("notifications",), {"enabled": False}),
                          ProfileChange("rv_away", "Away")]), backup_dir=tmp_path)  # order in the list does not matter
    assert cfg_of(st)["profiles"]["rv_away"]["notifications"] == {"enabled": False} and "rv_away" in st.cfg["profiles"]
    assert w.rollback(res.handle)
    assert "rv_away" not in st.cfg["profiles"] and "rv_away" not in cfg_of(st).get("profiles", {})


def test_nested_setting_read_back_tolerates_frigate_defaults(stub: Any, tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    # Frigate fills defaults around what we write: live alerts carries pre_capture/post_capture and float days
    st.raw_text = json.dumps({"cameras": {"front": {}}})
    alerts = {"pre_capture": 5, "post_capture": 5, "retain": {"days": 10.0, "mode": "all"}}
    st.cfg["cameras"]["front"]["record"] = {"enabled": True, "alerts": alerts}
    w = Writer(c, allow_write=True)
    want = {"alerts": {"retain": {"days": 18, "mode": "motion"}}, "continuous": {"days": 3}}
    plan = w.plan([SettingChange("front", ("record",), want)])

    res = w.apply(plan, backup_dir=tmp_path)
    live = cfg_of(st)["record"]
    assert live["alerts"]["pre_capture"] == 5 and live["alerts"]["retain"] == {"days": 18, "mode": "motion"}  # merged, defaults kept
    with pytest.raises(WriteRefused, match="nothing to change"):
        w.plan([SettingChange("front", ("record",), want)])  # already covered: a no-op, not a diff
    assert res.ok


def test_setting_rollback_verifies_deleted_empty_node(stub: Any, tmp_path: Path) -> None:
    pytest.importorskip("yaml")
    st, c = stub
    st.raw_text = json.dumps({"cameras": {"front": {}}})
    st.cfg["cameras"]["front"].pop("review", None)
    w = Writer(c, allow_write=True)
    plan = w.plan([SettingChange("front", ("review", "alerts"), {"required_zones": ["rv_drive"]})])
    assert plan.undo_expect[0].fields == {}
    res = w.apply(plan, backup_dir=tmp_path)
    assert w.rollback(res.handle)  # live inverse API deletes node (None); must not falsely trigger save fallback
    assert not any(r[0] == "POST" for r in writes(st))


def test_empty_prefix_does_not_claim_foreign_items(stub: Any) -> None:
    _, c = stub
    w = Writer(c, allow_write=True, prefix="")
    with pytest.raises(WriteRefused, match="not created by us"):
        w.plan([zone("mine")])
    with pytest.raises(WriteRefused, match="not ours"):
        w.select_zones("front", off=["mine"])


def test_frigate_client_wraps_http_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    import urllib.request

    from raptor_optics.frigate import FrigateClient

    def boom(req: object, timeout: object = None) -> Any:
        raise http.client.BadStatusLine("bad")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(FrigateError, match="network: BadStatusLine"):
        FrigateClient("http://127.0.0.1:9").get("/api/version")
