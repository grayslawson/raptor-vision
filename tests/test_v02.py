"""v0.2: fallback chain, vote. Stub endpoints only; no network beyond 127.0.0.1."""

from __future__ import annotations

from typing import Any

import pytest

from raptor_optics.geometry import iou
from raptor_optics.label import Labeller, parse_regions, vote_regions
from raptor_optics.providers import ChatProvider, build_provider, parse_provider
from raptor_optics.tasks import parse_task
from raptor_optics.types import Region

from .conftest import Stub, chat, frame, rect


def provider(s: Stub) -> ChatProvider:
    p = build_provider("p", parse_provider("p", {"kind": "chat", "base_url": s.url, "path": "/chat/completions", "allow_frames": True}))
    assert isinstance(p, ChatProvider)
    return p


def reg(label: str, box: tuple[float, float, float, float], conf: float = 0.8) -> Region:
    return Region(label, [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])], conf, "t")


def by_model(replies: dict[str, Any]) -> Any:
    """A stub reply picking the body by the requested model; a missing model is a 500."""
    return lambda req: (200, chat(replies[req["model"]])) if req["model"] in replies else (500, {})


SKY = {"regions": [{"label": "sky", "polygon": rect(0, 0, 1, 0.4), "confidence": 0.9}]}
TASK = parse_task("t", {"mode": "model", "provider": "p", "model": "m1", "send_frames": True, "min_confidence": 0.3,
                        "fallback": [{"model": "m2"}, {"model": "m3"}]})


def test_fallback_moves_on_after_failure_and_after_empty(stub: Any) -> None:
    s: Stub = stub(by_model({"m2": {"regions": []}, "m3": SKY}))  # m1 fails (500), m2 answers with nothing, m3 draws
    out = Labeller(TASK, provider(s)).label(frame())
    assert [c["model"] for c in s.calls] == ["m1", "m2", "m3"] and [r.label for r in out] == ["sky"]
    s2: Stub = stub(by_model({"m1": SKY, "m2": SKY}))
    Labeller(TASK, provider(s2)).label(frame())
    assert [c["model"] for c in s2.calls] == ["m1"]  # the first usable answer stops the chain


def test_fallback_all_failed_is_empty_or_raises_when_strict(stub: Any) -> None:
    s: Stub = stub(by_model({}))
    assert Labeller(TASK, provider(s)).label(frame()) == [] and len(s.calls) == 3
    with pytest.raises(Exception, match=r"HTTP|status|500|error"):
        Labeller(TASK, provider(s), strict=True).label(frame())


def test_lenient_parse_rescales_and_defaults_confidence() -> None:
    out = parse_regions({"regions": [{"label": "sky", "polygon": [[0, 0], [1000, 0], [1000, 400], [0, 400]]},
                                     {"label": "yard", "polygon": [[0, 500], [640, 500], [640, 360], [0, 360]], "confidence": 85}]},
                        "x", 0.3, size=(640, 360))
    assert out[0].polygon[2] == (1.0, 0.4) and out[0].confidence == 0.5 and out[1].confidence == 0.85


def test_vote_keeps_the_majority_per_pixel() -> None:
    a = [reg("sky", (0, 0, 1, 0.5)), reg("yard", (0, 0.5, 1, 1))]
    b = [reg("sky", (0, 0, 1, 0.5)), reg("street", (0, 0.5, 1, 1))]
    c = [reg("sky", (0, 0, 1, 0.3)), reg("street", (0, 0.5, 1, 1))]
    out = {r.label: r for r in vote_regions([a, b, c], "vote:x")}
    assert set(out) == {"sky", "street"}  # yard had one vote of three
    assert iou(out["sky"].polygon, rect_poly(0, 0, 1, 0.5)) > 0.9 and iou(out["street"].polygon, rect_poly(0, 0.5, 1, 1)) > 0.9
    assert out["sky"].source == "vote:x"


def rect_poly(*b: float) -> list[tuple[float, float]]:
    return [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]


def test_vote_mode_asks_every_model_and_survives_one_failure(stub: Any) -> None:
    s: Stub = stub(by_model({"a": SKY, "b": SKY}))
    out = Labeller(TASK, provider(s), vote=("a", "b", "c")).label(frame())
    assert sorted(c["model"] for c in s.calls) == ["a", "b", "c"] and [r.label for r in out] == ["sky"] and out[0].source == "vote:a+b"
    s1: Stub = stub(by_model({"a": SKY}))
    assert Labeller(TASK, provider(s1), vote=("a", "b")).label(frame())[0].source.startswith("chat:")  # one answer: used as is
