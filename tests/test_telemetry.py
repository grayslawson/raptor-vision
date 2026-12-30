"""Unit tests for opt-in telemetry and sanitized bug reporting in raptor-vision."""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

from raptor_vision import cli, telemetry


def _make_exception(msg: str) -> tuple[type[BaseException], BaseException, TracebackType | None]:
    try:
        raise RuntimeError(msg)
    except RuntimeError as exc:
        return type(exc), exc, exc.__traceback__


def test_disabled_by_default_zero_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_open(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("network must not be called when telemetry is disabled")

    monkeypatch.setattr(urllib.request, "urlopen", fail_open)
    monkeypatch.setattr(urllib.request, "build_opener", fail_open)

    client = telemetry.TelemetryClient(tmp_path, env={})
    assert client.enabled is False
    assert client.send_heartbeat(telemetry.detect_features()) is False
    assert client.send_heartbeat_async(telemetry.detect_features()) is None
    et, ev, tb = _make_exception("boom")
    assert client.report_exception(et, ev, tb) is False


def test_endpoint_validation_and_no_redirect() -> None:
    assert telemetry.validate_endpoint("https://telemetry.example.org/in") == "https://telemetry.example.org/in"
    assert telemetry.validate_endpoint("http://127.0.0.1:8080/in") == "http://127.0.0.1:8080/in"
    assert telemetry.validate_endpoint("http://localhost:9000/in") == "http://localhost:9000/in"
    for bad in (
        "http://telemetry.example.org/in",
        "https://user:pass@telemetry.example.org/in",
        "ftp://telemetry.example.org/in",
        "https://telemetry.example.org/in#frag",
    ):
        with pytest.raises(ValueError):
            telemetry.validate_endpoint(bad)

    handler = telemetry._NoRedirectHandler()
    req = urllib.request.Request("https://telemetry.example.org/in")
    with pytest.raises(urllib.error.HTTPError, match="redirect refused"):
        handler.redirect_request(req, None, 307, "Temporary Redirect", {}, "https://other.example.org/")


def test_heartbeat_schema_and_rate_limit(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    now = [1_700_000_000.0]
    client = telemetry.TelemetryClient(
        tmp_path,
        env={telemetry.ENV_ENABLED: "1", telemetry.ENV_ENDPOINT: "https://telemetry.example.org/in"},
        poster=lambda url, payload, timeout: (sent.append(payload) or True),
        clock=lambda: now[0],
    )
    feats = telemetry.detect_features()
    assert client.send_heartbeat(feats) is True
    assert sent[0]["event"] == "install_heartbeat"
    assert sent[0]["app"] == "raptor-vision"
    assert client.send_heartbeat(feats) is False
    now[0] += telemetry.HEARTBEAT_INTERVAL_SEC
    assert client.send_heartbeat(feats) is True
    assert len(sent) == 2


def test_pii_secret_and_path_redaction() -> None:
    raw = (
        "rtsp://admin:pw@192.0.2.10/stream aa:bb:cc:dd:ee:ff [fe80::1] "
        "Authorization: Bearer secret-tok api_key=sk-123 password='p' "
        r"/home/alice/raptor-vision/src/raptor_vision/cli.py C:\Users\bob\raptor_vision\label.py"
    )
    safe = telemetry.sanitize_text(raw)
    for leaked in ("admin:pw", "192.0.2.10", "aa:bb:cc:dd:ee:ff", "fe80::1", "secret-tok", "sk-123", "/home/alice", "C:\\Users\\bob"):
        assert leaked not in safe
    assert "raptor_vision/cli.py" in safe
    assert "raptor_vision/label.py" in safe


def test_crash_dedup_and_daily_cap(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    now = [1_700_000_000.0]
    client = telemetry.TelemetryClient(
        tmp_path,
        env={telemetry.ENV_ENABLED: "1", telemetry.ENV_ENDPOINT: "https://telemetry.example.org/in"},
        poster=lambda url, payload, timeout: (sent.append(payload) or True),
        clock=lambda: now[0],
    )
    et, ev, tb = _make_exception("dup")
    assert client.report_exception(et, ev, tb) is True
    assert client.report_exception(et, ev, tb) is False
    for i in range(25):
        custom = type(f"Err{i}", (Exception,), {})
        client.report_exception(custom, custom("x"), None)
    assert len(sent) == telemetry.MAX_CRASHES_PER_DAY
    assert client.report_exception(KeyboardInterrupt, KeyboardInterrupt(), None) is False


def test_install_excepthooks_chaining(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(sys, "excepthook", lambda et, ev, tb: called.append(et.__name__))
    monkeypatch.setattr(threading, "excepthook", lambda args: called.append("thread"))
    client = telemetry.TelemetryClient(
        tmp_path,
        env={telemetry.ENV_ENABLED: "1", telemetry.ENV_ENDPOINT: "https://telemetry.example.org/in"},
        poster=lambda url, payload, timeout: True,
    )
    telemetry.install_excepthooks(client)
    et, ev, tb = _make_exception("boom")
    sys.excepthook(et, ev, tb)
    assert "RuntimeError" in called


def test_cli_telemetry_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["telemetry", "status", "--json", "--state-dir", str(tmp_path)]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["enabled"] is False

    assert cli.main(["telemetry", "preview", "--state-dir", str(tmp_path)]) == 0
    pv = json.loads(capsys.readouterr().out)
    assert pv["event"] == "install_heartbeat"
    assert pv["app"] == "raptor-vision"

    out_file = tmp_path / "bug.json"
    assert cli.main(["telemetry", "report", "--state-dir", str(tmp_path), "--out", str(out_file)]) == 0
    rep = json.loads(out_file.read_text(encoding="utf-8"))
    assert rep["event"] == "bug_report"
    assert "install_id" not in rep
