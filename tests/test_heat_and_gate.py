from __future__ import annotations

import json
from typing import Any

import pytest

from raptor_optics import frigate
from raptor_optics.frigate import FrigateClient, is_supported, minor_of


def test_version_gate_is_public() -> None:
    assert minor_of("0.18.3-abc") == "0.18" and minor_of("dev") is None
    assert is_supported("0.17.1") and not is_supported("0.19.0") and not is_supported("dev")
    assert is_supported("0.19.0", ("0.19",)) and frigate.SUPPORTED_VERSIONS == ("0.18", "0.17")


def test_client_read_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    c = FrigateClient("http://127.0.0.1:9")
    seen: list[tuple[str, dict[str, Any]]] = []

    def get(path: str, **kw: Any) -> bytes:
        seen.append((path, kw))
        return {"/api/events": b'[{"id": 1}, 3]', "/api/profiles": b'{"profiles": [], "active_profile": null}',
                "/api/profile/active": b'{"active_profile": "away"}',
                "/api/config": json.dumps({"cameras": {"f": {"zones": {"a": {"enabled": False}, "b": {}}}}}).encode()}.get(path, b"JPEG")

    monkeypatch.setattr(c, "get", get)
    assert c.events("front", 5, after=12.7, label="person") == [{"id": 1}]
    assert seen[-1][1] == {"cameras": "front", "limit": 5, "after": "12.7", "before": None, "labels": "person"}
    assert c.latest("front", 480) == b"JPEG" and seen[-1] == ("/api/front/latest.jpg", {"h": 480})
    assert c.recording_snapshot("front", 1.5) == b"JPEG" and seen[-1][0] == "/api/front/recordings/1.500/snapshot.jpg"
    assert c.profiles()["active_profile"] is None and c.active_profile() == "away"
    assert c.zone_states("f") == {"a": False, "b": True} and c.zone_states("nope") == {}
    with pytest.raises(ValueError):
        c.latest("../x")


def test_validate_fragment_walks_the_schema() -> None:
    pytest.importorskip("jsonschema")
    from raptor_optics.schema import validate_fragment

    zone = {"type": "object", "properties": {"coordinates": {"type": "string"}, "inertia": {"type": "integer"}}}
    cam = {"type": "object", "properties": {"zones": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Zone"}}}}
    schema = {"$defs": {"Zone": zone, "Cam": cam}, "type": "object",
              "properties": {"cameras": {"type": "object", "additionalProperties": {"$ref": "#/$defs/Cam"}}}}
    path = ("cameras", "front", "zones", "rv_a")
    assert validate_fragment(schema, path, {"coordinates": "0,0,1,0,1,1", "inertia": 3}) == []
    assert "not of type 'integer'" in validate_fragment(schema, path, {"inertia": "x"})[0]
    assert "not in this Frigate's schema" in validate_fragment(schema, ("cameras", "front", "nope", "x"), {})[0]

    # Multi-branch anyOf at leaf (e.g. Frigate hwaccel_args: string | list[str] | None) must keep all branches
    hw_schema = {
        "type": "object",
        "properties": {
            "hwaccel_args": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}, {"type": "null"}]}
        },
    }
    assert validate_fragment(hw_schema, ("hwaccel_args",), "preset-vaapi") == []
    assert validate_fragment(hw_schema, ("hwaccel_args",), ["-hwaccel", "vaapi"]) == []
    assert validate_fragment(hw_schema, ("hwaccel_args",), None) == []

    # Circular $ref must terminate cleanly instead of looping forever
    cyclic = {"$defs": {"A": {"$ref": "#/$defs/B"}, "B": {"$ref": "#/$defs/A"}}, "$ref": "#/$defs/A"}
    assert "not in this Frigate's schema" in validate_fragment(cyclic, ("x",), {})[0]
