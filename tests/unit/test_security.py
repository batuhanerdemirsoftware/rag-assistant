from __future__ import annotations

import os
import threading

import pytest

from ragassist.web import security
from ragassist.web.security import SlidingWindow, check_secret, escalation_token


def test_sliding_window() -> None:
    now = [0.0]
    window = SlidingWindow(2, 60, clock=lambda: now[0])
    assert window.allow("a") and window.allow("a")
    assert not window.allow("a") and window.allow("b")
    now[0] = 61
    assert window.allow("a") and window.allow("a")
    window.reset("a")
    assert window.allow("a")


def test_sliding_window_is_atomic_under_parallel_requests() -> None:
    window = SlidingWindow(5, 60)
    start = threading.Barrier(40)
    allowed: list[bool] = []

    def attempt() -> None:
        start.wait()
        allowed.append(window.allow("same-client"))

    threads = [threading.Thread(target=attempt) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert allowed.count(True) == 5


def test_sliding_window_drops_expired_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "MAX_TRACKED_KEYS", 3)
    now = [0.0]
    window = SlidingWindow(1, 60, clock=lambda: now[0])
    for n in range(4):
        window.allow(f"old-{n}")
    now[0] = 120
    window.allow("new")
    assert len(window) == 1


def test_check_secret() -> None:
    assert check_secret("s3cret", "s3cret")
    assert not check_secret("s3cret", "other")
    assert not check_secret("", "")  # an unset secret never matches


def test_escalation_token_is_bound_to_question_person_and_secret() -> None:
    token = escalation_token("k", 7, "leo")
    assert token == escalation_token("k", 7, "leo")
    assert token != escalation_token("k", 8, "leo")
    assert token != escalation_token("k", 7, "noor")
    assert token != escalation_token("other", 7, "leo")


def test_onnxruntime_telemetry_is_disabled_on_import() -> None:
    import ragassist  # noqa: F401

    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
