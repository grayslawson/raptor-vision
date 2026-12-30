"""Tests for code that had none: FrigateClient.schema and explicit pixel coordinates."""

from __future__ import annotations

import json
from typing import Any

import pytest

from raptor_optics.frigate import FrigateClient, FrigateError
from raptor_optics.label import Labeller, parse_regions
from raptor_optics.tasks import TaskConfig


# ------------------------------------------------------------------ pixel vs per-mille
def _poly(*pts: tuple[float, float]) -> dict[str, Any]:
    return {"regions": [{"label": "sky", "polygon": [list(p) for p in pts], "confidence": 0.9}]}


def test_pixels_on_a_small_picture_can_be_read_as_pixels() -> None:
    data = _poly((0, 0), (320, 0), (320, 180), (0, 180))
    assert parse_regions(data, "x", size=(640, 360))[0].polygon[2] == (0.32, 0.18)  # auto guesses per-mille
    px = parse_regions(data, "x", size=(640, 360), coords="pixels")[0].polygon
    assert px[2] == (0.5, 0.5)
    assert parse_regions(data, "x", size=(640, 360), coords="permille")[0].polygon[2] == (0.32, 0.18)


def test_pixels_outside_the_picture_or_without_size_are_skipped() -> None:
    assert parse_regions(_poly((0, 0), (700, 0), (700, 100)), "x", size=(640, 360), coords="pixels") == []
    assert parse_regions(_poly((0, 0), (300, 0), (300, 100)), "x", coords="pixels") == []
    assert parse_regions(_poly((0, 0), (0.5, 0), (0.5, 0.5)), "x", coords="pixels")  # fractions are always fractions
    with pytest.raises(ValueError):
        parse_regions(_poly((0, 0)), "x", coords="nope")
    with pytest.raises(ValueError):
        Labeller(TaskConfig(), None, coords="nope")


# ------------------------------------------------------------------ FrigateClient.schema
def test_client_schema_reads_and_validates_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    c = FrigateClient("http://127.0.0.1:9")
    monkeypatch.setattr(c, "get", lambda path, **kw: json.dumps({"$defs": {}, "type": "object"}).encode())
    assert c.schema()["type"] == "object"
    monkeypatch.setattr(c, "get", lambda path, **kw: b"[]")
    with pytest.raises(FrigateError, match="not an object"):
        c.schema()
    monkeypatch.setattr(c, "get", lambda path, **kw: b"<html>")
    with pytest.raises(FrigateError, match="non-json"):
        c.schema()
