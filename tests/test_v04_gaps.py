"""Tests for code that had none: OnnxSegmenter, FrigateClient.schema, the OWLv2 entry pass, explicit pixel coordinates."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import types
from collections.abc import Iterator
from typing import Any

import pytest
from PIL import Image

from raptor_vision import entry, owl
from raptor_vision.frigate import FrigateClient, FrigateError
from raptor_vision.label import Labeller, parse_regions
from raptor_vision.tasks import TaskConfig
from raptor_vision.types import Frame

from .conftest import frame, scene_jpeg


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


# ------------------------------------------------------------------ OnnxSegmenter with a fake runtime
np = pytest.importorskip("numpy")


class _Sess:
    def __init__(self, path: str, providers: list[str]) -> None:
        self.path, self.providers = path, providers

    def get_inputs(self) -> list[Any]:
        return [types.SimpleNamespace(name="pixel_values")]

    def run(self, _out: Any, feeds: dict[str, Any]) -> list[Any]:
        x = feeds["pixel_values"]
        assert x.shape == (1, 3, 8, 8) and x.dtype == np.float32
        logits = np.zeros((1, 3, 8, 8), dtype=np.float32)
        logits[0, 1, :4] = 5.0  # class 1 on the top half
        logits[0, 2, 4:] = 5.0  # class 2 on the bottom half
        return [logits]


@pytest.fixture
def fake_ort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(InferenceSession=_Sess))


def test_onnx_segmenter_maps_classes_to_surfaces(fake_ort: None, tmp_path: Any) -> None:
    from raptor_vision.segment import OnnxSegmenter, S

    (tmp_path / "config.json").write_text(json.dumps({"id2label": {"0": "wall", "1": "sky", "2": "road, route"}}))
    seg = OnnxSegmenter(tmp_path / "model.onnx", size=8)
    assert list(seg.lut) == [S["building"], S["sky"], S["road"]]
    out = seg.segment(scene_jpeg())
    assert out.shape == (8, 8) and out.dtype == np.uint8
    assert (out[:4] == S["sky"]).all() and (out[4:] == S["road"]).all()


def test_onnx_segmenter_unknown_class_is_other_and_missing_labels_raise(fake_ort: None, tmp_path: Any) -> None:
    from raptor_vision.segment import OnnxSegmenter, S

    (tmp_path / "labels.json").write_text(json.dumps({"id2label": {"0": "teapot"}}))
    assert OnnxSegmenter(tmp_path / "m.onnx", tmp_path / "labels.json", size=8).lut[0] == S["other"]
    with pytest.raises(OSError):
        OnnxSegmenter(tmp_path / "m.onnx", size=8)  # no config.json next to the model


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


# ------------------------------------------------------------------ OWLv2 entry pass, model mocked
class _T:
    def __init__(self, v: Any) -> None:
        self.v = v

    def tolist(self) -> Any:
        return self.v


class _Torch:
    @staticmethod
    @contextlib.contextmanager
    def no_grad() -> Iterator[None]:
        yield

    @staticmethod
    def tensor(v: Any) -> Any:
        return v


class _Proc:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, **kw: Any) -> dict[str, Any]:
        return kw

    def post_process_grounded_object_detection(self, out: Any, threshold: float, target_sizes: Any) -> list[dict[str, Any]]:
        self.calls.append("zero")
        s = target_sizes[0][0]  # square side in pixels: boxes below are pixel boxes of the padded square
        return [{"boxes": _T([[0.1 * s, 0.2 * s, 0.3 * s, 0.6 * s], [0, 0, 0.05 * s, 0.05 * s]]),
                 "scores": _T([0.5, 0.2]), "labels": _T([0, 1])}]

    def post_process_image_guided_detection(self, out: Any, threshold: float, nms_threshold: float,
                                            target_sizes: Any) -> list[dict[str, Any]]:
        self.calls.append("guided")
        s = target_sizes[0][0]
        return [{"boxes": _T([[0.4 * s, 0.1 * s, 0.5 * s, 0.3 * s], [0.0, 0.0, 0.1 * s, 0.1 * s]]), "scores": _T([0.4, 0.9])}]


class _Net:
    def __call__(self, **kw: Any) -> str:
        return "out"

    def image_guided_detection(self, **kw: Any) -> str:
        return "out"


@pytest.fixture
def fake_owl(monkeypatch: pytest.MonkeyPatch) -> _Proc:
    proc = _Proc()
    monkeypatch.setattr(owl, "_load", lambda name: (_Torch, proc, _Net()))
    return proc


def test_owl_zero_shot_maps_boxes_to_frame_fractions(fake_owl: _Proc) -> None:
    img = Image.open(io.BytesIO(scene_jpeg()))  # 640x360
    out = owl.zero_shot(img, [(0.0, 0.5), (0.5, 1.0)], top=1)
    assert [o[0] for o in out] == ["door", "door"]  # label 0 is "a door"; top=1 keeps the best box per tile
    (x0, y0, _x1, _y1), score = out[0][1], out[0][2]
    # tile is 320x360, padded square side 360: x = 0.1*360/320 of the tile, y = 0.2*360/360
    assert abs(x0 - 0.1 * 360 / 320 * 0.5) < 1e-6 and abs(y0 - 0.2) < 1e-6 and score == 0.5
    assert out[1][1][0] > 0.5  # the right tile's boxes land in the right half
    gate = owl.zero_shot(img, [(0.0, 1.0)], top=2)
    assert [g[0] for g in gate] == ["door", "gate"]  # label 1 is "a gate"


def test_owl_image_guided_returns_best_first(fake_owl: _Proc) -> None:
    img = Image.open(io.BytesIO(scene_jpeg()))
    out = owl.image_guided(img, img.crop((0, 0, 50, 50)), top=2)
    assert out[0][1] == 0.9 and out[1][1] == 0.4


def test_owl_missing_extra_gives_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    owl._load.cache_clear()
    monkeypatch.setitem(sys.modules, "torch", None)
    with pytest.raises(ImportError, match=r"raptor-vision\[entry\]"):
        owl._load("x")


def test_entry_pass_with_owl_adds_candidates_and_match_confirmed_owl(fake_owl: _Proc) -> None:
    class Dead:
        name = "dead"

        def complete(self, *a: Any, **k: Any) -> Any:
            from raptor_vision.providers import ProviderError

            raise ProviderError("down")

    found = entry.propose_entries(frame(), Dead(), "m", owl=True)  # type: ignore[arg-type]
    assert found and all(r.source == "owlv2" and r.extra["needs_confirmation"] for r in found)
    crop = io.BytesIO()
    Image.new("RGB", (40, 40), (200, 200, 200)).save(crop, "JPEG")
    hit = entry.match_confirmed(frame(), [("door", crop.getvalue())], owl=True)
    assert len(hit) == 1 and hit[0].source == "owlv2" and hit[0].label == "door" and hit[0].confidence == 0.9
    assert isinstance(frame(), Frame)
