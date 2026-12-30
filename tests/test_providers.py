"""Provider config, call budget, per-model cooldown (ported from Osprey test_assist_models / test_assist_provider_cooldown)."""

from __future__ import annotations

from typing import Any

import pytest

from raptor_optics.providers import (
    Budget,
    ChatProvider,
    ProviderAuthError,
    ProviderCooldownError,
    ProviderError,
    build_provider,
    parse_provider,
)
from raptor_optics.tasks import TaskConfig, parse_task

from .conftest import Stub, chat


def _provider(url: str, now: list[float], **raw: Any) -> Any:
    cfg = parse_provider("gw", {"kind": "decisions", "base_url": url, "path": "/decisions", **raw})
    return build_provider("gw", cfg, clock=lambda: now[0])


def _ask(p: Any, model: str) -> None:
    p.decide(model, ["state"], {"q": {"type": "noul", "instructions": "?"}})


def test_daily_cap_skips_the_model_until_the_next_utc_day(stub: Any) -> None:
    replies = [(429, {"error": {"message": "litellm.RateLimitError: No deployments available for selected model"}})]
    s: Stub = stub(lambda req: replies.pop(0) if replies else (200, {"answers": {}}))
    now = [1_800_000_000.0 + 3600]  # an hour into a UTC day
    p = _provider(s.url, now)
    with pytest.raises(ProviderError):
        _ask(p, "capped")
    with pytest.raises(ProviderError, match="cooling down"):
        _ask(p, "capped")
    _ask(p, "other")  # another model on the same provider is unaffected
    assert [c["model"] for c in s.calls] == ["capped", "other"]
    now[0] += 86400 - 3600
    _ask(p, "capped")
    assert [c["model"] for c in s.calls] == ["capped", "other", "capped"]


def test_rate_limit_backs_off_and_doubles_then_resets_on_success(stub: Any) -> None:
    replies = [(429, {"error": {"message": "rate limited"}}), (502, {"error": {"message": "bad gateway"}})]
    s: Stub = stub(lambda req: replies.pop(0) if replies else (200, {"answers": {}}))
    now = [1_800_000_000.0]
    p = _provider(s.url, now)
    with pytest.raises(ProviderError):
        _ask(p, "m")
    with pytest.raises(ProviderError, match="cooling down"):
        _ask(p, "m")
    now[0] += 61
    with pytest.raises(ProviderError, match="http 502"):
        _ask(p, "m")
    now[0] += 61  # backoff doubled to 120 s
    with pytest.raises(ProviderError, match="cooling down"):
        _ask(p, "m")
    now[0] += 60
    _ask(p, "m")
    _ask(p, "m")
    assert len(s.calls) == 4


def test_refused_key_backs_off_an_hour_doubling_to_a_day(stub: Any) -> None:
    blocked = (401, {"error": {"message": "Authentication Error, Key is blocked."}})
    replies = [blocked] * 7
    s: Stub = stub(lambda req: replies.pop(0) if replies else (200, {"answers": {}}))
    now = [1_800_000_000.0]
    p = _provider(s.url, now)
    waits = []
    for _ in range(7):
        with pytest.raises(ProviderError, match="http 401"):
            _ask(p, "m")
        wait = 0
        while True:  # find when the model is called again, in 1 h steps
            wait += 3600
            now[0] += 3600
            if not p._cooling("m"):
                break
        waits.append(wait // 3600)
    assert waits == [1, 2, 4, 8, 16, 24, 24]  # hours, capped at a day
    assert len(s.calls) == 7
    _ask(p, "m")  # the key works again: the cooldown clears
    _ask(p, "m")
    assert len(s.calls) == 9


def test_extra_body_and_chat_request_shape(stub: Any) -> None:
    s: Stub = stub(lambda req: (200, chat({"ok": True})))
    cfg = parse_provider("c", {"kind": "chat", "base_url": s.url, "private": True,
                               "extra_body": {"provider": {"data_collection": "deny"}}, "json_schema": True})
    assert cfg.private
    p = build_provider("c", cfg)
    assert isinstance(p, ChatProvider)
    reply = p.complete("m1", "sys", "hello", [b"jpeg"], {"type": "object"})
    assert reply.data == {"ok": True} and reply.tokens_in == 10 and reply.model == "stub"
    req = s.calls[0]
    assert req["provider"] == {"data_collection": "deny"} and req["temperature"] == 0
    assert req["response_format"]["json_schema"]["name"] == "raptor_optics"
    assert req["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_key_from_env_and_unreadable_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RV_KEY", "secret")
    p = build_provider("p", parse_provider("p", {"kind": "chat", "base_url": "http://a", "api_key_env": "RV_KEY"}))
    assert p._key() == "secret"  # type: ignore[union-attr]
    bad = build_provider("p", parse_provider("p", {"kind": "chat", "base_url": "http://a", "api_key_file": "/nope/key"}))
    with pytest.raises(ProviderError, match="key file unreadable"):
        bad._key()  # type: ignore[union-attr]


def test_budget_window() -> None:
    now = [0.0]
    b = Budget(2, 3, lambda: now[0])
    b.record()
    b.record()
    assert not b.allow() and b.left == 0
    now[0] = 3601
    assert b.allow() and b.calls_today == 2 and b.left == 1
    b.record()
    now[0] = 3700
    assert not b.allow()  # day cap
    now[0] = 100000
    assert b.allow() and b.calls_today == 0


@pytest.mark.parametrize("raw", [
    {"kind": "chat"}, {"kind": "x", "base_url": "http://a"}, {"kind": "chat", "base_url": "ftp://a"},
    {"kind": "chat", "base_url": "http://a", "bogus": 1}, {"kind": "chat", "base_url": "http://a", "timeout_sec": 0},
    {"kind": "chat", "base_url": "http://a", "timeout_sec": 301}, {"kind": "chat", "base_url": "http://a", "allow_frames": "yes"},
    {"kind": "decisions", "base_url": "http://a", "json_schema": True},
    {"kind": "chat", "base_url": "http://a", "max_calls_per_hour": 0},
    {"kind": "chat", "base_url": "http://a", "headers": {"Authorization": "x"}},
    {"kind": "chat", "base_url": "http://a", "path": "chat"},
    {"kind": "chat", "base_url": "http://a", "private": "yes"}, {"kind": "chat", "base_url": "http://a", "extra_body": []},
])
def test_parse_provider_rejects(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        parse_provider("p", raw)


def test_parse_provider_defaults() -> None:
    c = parse_provider("p", {"kind": "decisions", "base_url": "http://a/"})
    assert (c.path, c.base_url, c.allow_frames, c.private, c.extra_body, c.timeout_sec, c.max_calls_per_hour, c.max_calls_per_day) == (
        "/decisions", "http://a", False, False, {}, 30, 120, 2000)
    assert parse_provider("p", {"kind": "chat", "base_url": "http://a"}).path == "/chat/completions"


@pytest.mark.parametrize("raw", [
    {"mode": "model"}, {"mode": "both", "provider": "p"}, {"mode": "nope"}, {"min_confidence": 1.5}, {"send_frames": 1},
    {"zzz": 1}, {"threshold": 2}, {"fallback": [{"model": "m", "x": 1}]}, {"fallback": [{"model": "m", "threshold": -1}]},
])
def test_parse_task_rejects(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        parse_task("survey.label", raw)


def test_parse_task() -> None:
    assert parse_task("t", {}) == TaskConfig()
    t = parse_task("t", {"mode": "both", "provider": "p", "model": "m", "send_frames": True, "min_confidence": 0.5,
                         "threshold": 0.4, "fallback": [{"model": "m2", "threshold": 0.3}, {"model": "m3"}]})
    assert (t.mode, t.send_frames, t.min_confidence, t.threshold) == ("both", True, 0.5, 0.4)
    assert t.fallback == (("m2", 0.3), ("m3", None))


def test_key_failure_does_not_burn_budget() -> None:
    p = build_provider("p", parse_provider("p", {"kind": "decisions", "base_url": "http://127.0.0.1:9",
                                                 "api_key_file": "/nope/missing-key", "max_calls_per_hour": 1}))
    with pytest.raises(ProviderError, match="key file unreadable"):
        _ask(p, "m")
    assert p.budget.calls_today == 0
    assert p.budget.left == 1


def test_oversized_response_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    from raptor_optics import providers

    class HugeResp:
        def __enter__(self) -> HugeResp:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def read(self, n: int = -1) -> bytes:
            assert n == providers._MAX_RESPONSE_BYTES + 1
            return b"x" * (providers._MAX_RESPONSE_BYTES + 1)

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: HugeResp())
    p = build_provider("p", parse_provider("p", {"kind": "decisions", "base_url": "http://127.0.0.1:9"}))
    with pytest.raises(ProviderError, match="response too large"):
        _ask(p, "m")


def test_budget_try_record_is_atomic_under_concurrency() -> None:
    from concurrent.futures import ThreadPoolExecutor

    b = Budget(3, 10, lambda: 100.0)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: b.try_record(), range(20)))
    assert sum(results) == 3
    assert b.calls_today == 3
    assert b.left == 0


def test_http_exception_and_non_finite_usage_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    import urllib.request

    def drop(req: object, timeout: object = None) -> Any:
        raise http.client.IncompleteRead(b"partial")

    monkeypatch.setattr(urllib.request, "urlopen", drop)
    p = build_provider("p", parse_provider("p", {"kind": "decisions", "base_url": "http://127.0.0.1:9"}))
    with pytest.raises(ProviderError, match="network: IncompleteRead"):
        _ask(p, "m")

    from raptor_optics.providers import _int_or_none, _num

    assert _num(float("nan")) is None and _num(float("inf")) is None and _num(1.5) == 1.5
    assert _int_or_none(float("nan")) is None and _int_or_none(float("inf")) is None and _int_or_none(12) == 12


@pytest.mark.parametrize("bad_fb", ["m2", None, 123, {}])
def test_parse_task_rejects_non_list_fallback(bad_fb: Any) -> None:
    with pytest.raises(ValueError, match="fallback must be a list"):
        parse_task("t", {"mode": "model", "provider": "p", "model": "m", "fallback": bad_fb})


@pytest.mark.parametrize("status_code", [401, 403])
def test_auth_error_raised_on_401_and_403(stub: Any, status_code: int) -> None:
    s: Stub = stub(lambda req: (status_code, {"error": {"message": "forbidden"}}))
    now = [1_800_000_000.0]
    p = _provider(s.url, now)
    with pytest.raises(ProviderAuthError) as exc_info:
        _ask(p, "m")
    exc = exc_info.value
    assert isinstance(exc, ProviderError)
    assert exc.status_code == status_code
    assert str(exc) == f"http {status_code}"

    # Subsequent call within cooldown raises ProviderCooldownError
    now[0] += 600.0
    with pytest.raises(ProviderCooldownError) as cool_info:
        _ask(p, "m")
    cool = cool_info.value
    assert isinstance(cool, ProviderError)
    assert cool.reason == "auth_refused"
    assert cool.retry_after == pytest.approx(3000.0)
    assert "cooling down" in str(cool)


def test_cooldown_error_reasons_and_retry_after(stub: Any) -> None:
    # daily_cap via 429 cap marker
    s_cap: Stub = stub(lambda req: (429, {"error": {"message": "No deployments available"}}))
    now = [1_800_000_000.0 + 3600]
    p_cap = _provider(s_cap.url, now)
    with pytest.raises(ProviderError):
        _ask(p_cap, "m")
    with pytest.raises(ProviderCooldownError) as cap_info:
        _ask(p_cap, "m")
    assert cap_info.value.reason == "daily_cap"
    assert cap_info.value.retry_after == pytest.approx(86400.0 - (now[0] % 86400.0))
    assert "cooling down" in str(cap_info.value)

    # daily_cap via 403 still raises ProviderAuthError on the HTTP response itself
    s_403_cap: Stub = stub(lambda req: (403, {"error": {"message": "quota exceeded"}}))
    p_403 = _provider(s_403_cap.url, now)
    with pytest.raises(ProviderAuthError) as auth_info:
        _ask(p_403, "m")
    assert auth_info.value.status_code == 403
    assert str(auth_info.value) == "http 403"
    with pytest.raises(ProviderCooldownError) as cap_403_info:
        _ask(p_403, "m")
    assert cap_403_info.value.reason == "daily_cap"
    assert cap_403_info.value.retry_after > 0

    # rate_limit (429) and server_error (502)
    s_rl: Stub = stub(lambda req: (429, {"error": {"message": "slow down"}}))
    now_rl = [1_800_000_000.0]
    p_rl = _provider(s_rl.url, now_rl)
    with pytest.raises(ProviderError, match="http 429"):
        _ask(p_rl, "m")
    now_rl[0] += 15.0
    with pytest.raises(ProviderCooldownError) as rl_info:
        _ask(p_rl, "m")
    assert rl_info.value.reason == "rate_limit"
    assert rl_info.value.retry_after == pytest.approx(45.0)
    assert "cooling down" in str(rl_info.value)

    s_502: Stub = stub(lambda req: (502, {"error": {"message": "bad gateway"}}))
    now_502 = [1_800_000_000.0]
    p_502 = _provider(s_502.url, now_502)
    with pytest.raises(ProviderError, match="http 502"):
        _ask(p_502, "m")
    with pytest.raises(ProviderCooldownError) as srv_info:
        _ask(p_502, "m")
    assert srv_info.value.reason == "server_error"
    assert srv_info.value.retry_after == pytest.approx(60.0)
    assert "cooling down" in str(srv_info.value)


def test_cooldown_error_clamps_negative_retry_after() -> None:
    exc = ProviderCooldownError("rate_limit", -5.0)
    assert exc.reason == "rate_limit"
    assert exc.retry_after == 0.0
    assert "cooling down" in str(exc)
