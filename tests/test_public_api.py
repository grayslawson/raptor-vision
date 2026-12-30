from __future__ import annotations

import importlib
from importlib import resources

import raptor_optics


def test_every_export_resolves_and_is_listed() -> None:
    for name in raptor_optics.__all__:
        assert getattr(raptor_optics, name) is not None
    assert raptor_optics.Writer.__module__ == "raptor_optics.frigate"
    assert raptor_optics.__version__ and raptor_optics.__version__[0].isdigit()


def test_unknown_attribute_raises() -> None:
    try:
        raptor_optics.nope  # type: ignore[attr-defined]  # noqa: B018
    except AttributeError:
        return
    raise AssertionError("expected AttributeError")


def test_typed_marker_ships() -> None:
    assert resources.files("raptor_optics").joinpath("py.typed").is_file()


def test_submodules_import() -> None:
    for m in ("types", "providers", "tasks", "labels", "label", "geometry", "mapstore", "frigate", "schema"):
        importlib.import_module(f"raptor_optics.{m}")
    assert issubclass(raptor_optics.ProviderAuthError, raptor_optics.ProviderError)
    assert issubclass(raptor_optics.ProviderCooldownError, raptor_optics.ProviderError)
