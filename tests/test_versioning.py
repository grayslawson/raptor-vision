from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_bump_module() -> ModuleType:
    script = REPO_ROOT / "scripts" / "bump_version.py"
    spec = importlib.util.spec_from_file_location("bump_version", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


bump = _load_bump_module()


def test_parse_version_valid_and_leading_v() -> None:
    assert str(bump.parse_version("0.4.1")) == "0.4.1"
    assert str(bump.parse_version("v0.5.0b1")) == "0.5.0b1"
    assert str(bump.parse_version("0.5.0b2.dev20261230")) == "0.5.0b2.dev20261230"
    assert str(bump.parse_version("1.2.3rc4")) == "1.2.3rc4"


@pytest.mark.parametrize("raw", ["", "0.4", "0.4.1-beta.1", "latest", "1.2.3.foo"])
def test_parse_version_rejects_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        bump.parse_version(raw)


def test_pep440_strict_ordering() -> None:
    ordered = [
        "0.4.1",
        "0.4.2.dev20261229",
        "0.4.2.dev20261230",
        "0.4.2",
        "0.5.0a1.dev20261231",
        "0.5.0a1",
        "0.5.0b1",
        "0.5.0b2.dev20270101",
        "0.5.0b2",
        "0.5.0rc1",
        "0.5.0",
    ]
    keys = [bump.parse_version(v).sort_key() for v in ordered]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)


def test_next_nightly() -> None:
    assert bump.next_nightly("0.4.1", "20261230") == "0.4.2.dev20261230"
    assert bump.next_nightly("0.5.0b1", "20261230") == "0.5.0b2.dev20261230"
    assert bump.next_nightly("0.5.0b2.dev20261229", "20261230") == "0.5.0b2.dev20261230"
    with pytest.raises(ValueError):
        bump.next_nightly("0.4.1", "2026-12-30")


def test_classify_commits() -> None:
    assert bump.classify_commits([]) == "none"
    assert bump.classify_commits(["chore(release): prepare v0.4.1", "ci: speed up cache", "test: add unit test"]) == "none"
    assert bump.classify_commits(["style: format", "refactor: simplify helper", "docs: update guide"]) == "none"
    assert bump.classify_commits(["build(deps): bump actions/checkout from 4 to 7"]) == "none"
    assert bump.classify_commits(["non-conventional title here"]) == "none"
    assert bump.classify_commits(["fix(frigate): handle missing node"]) == "patch"
    assert bump.classify_commits(["perf: avoid extra decode"]) == "patch"
    assert bump.classify_commits(["sec: cap payload size"]) == "patch"
    assert bump.classify_commits(["security(providers): redact key"]) == "patch"
    assert bump.classify_commits(["packaging: ship py.typed marker"]) == "patch"
    assert bump.classify_commits(["build: tighten wheel filter"]) == "patch"
    assert bump.classify_commits(["fix: small bug", "feat(cli): add cache flag"]) == "minor"
    assert bump.classify_commits(["feat(api)!: rename Labeller arg"]) == "major"
    assert bump.classify_commits(["fix: adjust contract\n\nBREAKING CHANGE: drops old alias"]) == "major"
    assert bump.classify_commits(["fix: adjust contract\n\nBREAKING-CHANGE: drops old alias"]) == "major"


def test_next_release_channels_and_bumps() -> None:
    assert bump.next_release("0.4.1", "patch") == "0.4.2"
    assert bump.next_release("0.4.1", "minor") == "0.5.0"
    assert bump.next_release("0.4.1", "major", channel="auto") == "0.5.0"
    assert bump.next_release("0.4.1", "major", channel="stable") == "1.0.0"
    assert bump.next_release("1.2.3", "major") == "2.0.0"
    assert bump.next_release("0.4.1", "alpha") == "0.4.2a1"
    assert bump.next_release("0.4.2a1", "beta") == "0.4.2b1"
    assert bump.next_release("0.4.2b1", "patch", channel="auto") == "0.4.2b2"
    assert bump.next_release("0.4.2b1", "rc") == "0.4.2rc1"
    assert bump.next_release("0.4.2rc1", "final") == "0.4.2"
    assert bump.next_release("0.4.2b2", "patch", channel="stable") == "0.4.2"
    with pytest.raises(ValueError):
        bump.next_release("0.4.1", "none")


def test_apply_version_sync_and_dry_run(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "raptor-vision"\nversion = "0.4.1"\n\n[tool.demo]\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    readme = tmp_path / "README.md"
    readme.write_text(
        '![Release](https://img.shields.io/badge/version-0.4.1-1d4ed8?style=flat-square)\n'
        'pip install "raptor-vision @ git+https://github.com/grayslawson/raptor-vision@v0.4.1"\n'
        'pip install "raptor-vision[yaml] @ git+https://github.com/grayslawson/raptor-vision@v0.4.0"\n'
        '- **Refused-key backoff (0.4.1):** unchanged historical note.\n',
        encoding="utf-8",
    )
    guide = tmp_path / "docs" / "install.md"
    guide.write_text(
        'Install: pip install "raptor-vision @ git+https://github.com/grayslawson/raptor-vision@v0.4.1"\n',
        encoding="utf-8",
    )

    dry = bump.apply_version(tmp_path, "0.4.2", dry_run=True)
    assert set(dry) == {"pyproject.toml", "README.md", "docs/install.md"}
    assert 'version = "0.4.1"' in pyproject.read_text(encoding="utf-8")

    changed = bump.apply_version(tmp_path, "0.4.2")
    assert set(changed) == {"pyproject.toml", "README.md", "docs/install.md"}
    assert 'version = "0.4.2"' in pyproject.read_text(encoding="utf-8")
    assert 'version = "9.9.9"' in pyproject.read_text(encoding="utf-8")
    readme_after = readme.read_text(encoding="utf-8")
    assert "version-0.4.2-1d4ed8" in readme_after
    assert "raptor-vision@v0.4.2" in readme_after
    assert "raptor-vision@v0.4.0" in readme_after
    assert "(0.4.1)" in readme_after
    assert "raptor-vision@v0.4.2" in guide.read_text(encoding="utf-8")

    # --pyproject-only leaves README and docs untouched (used by nightly builds)
    nightly_changed = bump.apply_version(tmp_path, "0.4.3.dev20261230", pyproject_only=True)
    assert nightly_changed == ["pyproject.toml"]
    assert 'version = "0.4.3.dev20261230"' in pyproject.read_text(encoding="utf-8")
    assert "version-0.4.2-1d4ed8" in readme.read_text(encoding="utf-8")


def test_apply_version_missing_project_section_writes_nothing(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[tool.other]\nversion = "0.4.1"\n', encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("version-0.4.1-blue\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        bump.apply_version(tmp_path, "0.4.2")
    assert readme.read_text(encoding="utf-8") == "version-0.4.1-blue\n"


def test_cli_next_nightly_and_next_release(capsys: pytest.CaptureFixture[str]) -> None:
    assert bump.main(["--root", str(REPO_ROOT), "next-nightly", "--from-version", "0.4.1", "--date", "20261230"]) == 0
    assert capsys.readouterr().out.strip() == "0.4.2.dev20261230"
    assert bump.main(["--root", str(REPO_ROOT), "next-release", "--from-version", "0.4.1", "--bump", "minor"]) == 0
    assert capsys.readouterr().out.strip() == "0.5.0"
