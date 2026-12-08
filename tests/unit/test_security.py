from __future__ import annotations

import os

from ragassist.web.security import SlidingWindow, check_secret, escalation_token


def test_sliding_window() -> None:
    now = [0.0]
    window = SlidingWindow(2, 60, clock=lambda: now[0])
    window.hit("a")
    window.hit("a")
    assert window.blocked("a") and not window.blocked("b")
    now[0] = 61
    assert not window.blocked("a")
    window.hit("a")
    window.hit("a")
    window.reset("a")
    assert not window.blocked("a")


def test_check_secret() -> None:
    assert check_secret("s3cret", "s3cret")
    assert not check_secret("s3cret", "other")
    assert not check_secret("", "")  # an unset secret never matches


def test_escalation_token_is_bound_to_question_and_secret() -> None:
    token = escalation_token("k", 7)
    assert token == escalation_token("k", 7)
    assert token != escalation_token("k", 8)
    assert token != escalation_token("other", 7)


def test_onnxruntime_telemetry_is_disabled_on_import() -> None:
    import ragassist  # noqa: F401

    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
