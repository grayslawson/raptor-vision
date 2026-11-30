from __future__ import annotations

import importlib
from importlib import resources

import raptor_vision


def test_every_export_resolves_and_is_listed() -> None:
    for name in raptor_vision.__all__:
        assert getattr(raptor_vision, name) is not None
    assert raptor_vision.Writer.__module__ == "raptor_vision.frigate"
    assert raptor_vision.__version__ and raptor_vision.__version__[0].isdigit()


def test_unknown_attribute_raises() -> None:
    try:
        raptor_vision.nope  # type: ignore[attr-defined]  # noqa: B018
    except AttributeError:
        return
    raise AssertionError("expected AttributeError")


def test_typed_marker_ships() -> None:
    assert resources.files("raptor_vision").joinpath("py.typed").is_file()


def test_submodules_import() -> None:
    for m in ("types", "providers", "tasks", "labels", "label", "geometry", "interest", "mapstore", "frigate", "entry"):
        importlib.import_module(f"raptor_vision.{m}")
