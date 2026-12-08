"""The `rag` command line, end to end with the real pinned models."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from typer.testing import CliRunner

from ragassist.cli import app
from ragassist.config import get_settings
from tests.conftest import MODEL_DIR
from tests.helpers import DOCS, ROOT
from tests.integration.conftest import URLS

pytestmark = pytest.mark.models


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, migrated: None) -> CliRunner:
    monkeypatch.setenv("MODEL_DIR", str(MODEL_DIR))
    monkeypatch.setenv("LOG_FORMAT", "console")
    get_settings.cache_clear()
    yield CliRunner()
    get_settings.cache_clear()


def invoke(runner: CliRunner, monkeypatch: pytest.MonkeyPatch, role: str, *args: str) -> str:
    monkeypatch.setenv("DATABASE_URL", URLS[role] or "")
    get_settings.cache_clear()
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_seed_index_ask_and_eval(
    run: CliRunner, monkeypatch: pytest.MonkeyPatch, owner_engine: Engine, tmp_path: Path
) -> None:
    assert "4 new, 0 already present" in invoke(run, monkeypatch, "web", "seed", str(DOCS))
    assert "0 new, 4 already present" in invoke(run, monkeypatch, "web", "seed", str(DOCS))
    assert "processed 4 document(s)" in invoke(run, monkeypatch, "worker", "index")
    out = invoke(run, monkeypatch, "web", "ask", "How many days of paid annual leave do I get?")
    answer = json.loads(out[out.index("{") :])
    assert answer["outcome"] == "answered"
    assert answer["citations"][0]["source"].startswith("Employee Handbook 2026 › 3.1")

    questions = tmp_path / "q.yaml"
    questions.write_text(
        "questions:\n"
        "  - {id: a1, split: dev, expect: answer, question: 'What is the hotel budget per night?',"
        " sources: [{file: employee-handbook-2026.pdf, section: '5.2 Hotels'}]}\n"
        "  - {id: r1, split: test, expect: refuse, question: 'Who won the World Cup in 2022?'}\n"
    )
    summary = invoke(run, monkeypatch, "web", "eval", str(questions), "--out", str(tmp_path))
    assert "| Refused when it should | – | 1/1 (100 %) | 1/1 (100 %) |" in summary
    report = json.loads((tmp_path / "report.json").read_text())
    assert [r["correct"] for r in report["results"]] == [True, True]
    assert report["summary"]["all"]["fabrications_caught"]["n"] == 3
    with owner_engine.connect() as conn:  # the eval does not write to the question log
        assert conn.execute(text("SELECT count(*) FROM rag.questions")).scalar_one() == 0


def test_fetch_models_is_a_no_op_when_files_are_verified(run: CliRunner) -> None:
    result = run.invoke(app, ["fetch-models", str(MODEL_DIR)])
    assert result.exit_code == 0 and "models ready" in result.output


def test_worker_command_runs_the_loop(
    run: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ragassist import worker as worker_module

    started: list[bool] = []
    monkeypatch.setattr(worker_module.Worker, "run_forever", lambda self: started.append(True))
    monkeypatch.setenv("WORKER_HEARTBEAT_FILE", str(tmp_path / "hb"))
    invoke(run, monkeypatch, "worker", "worker")
    assert started == [True]


def test_eval_report_in_repo_matches_question_set() -> None:
    report = json.loads((ROOT / "eval" / "report.json").read_text())
    ids = [r["id"] for r in report["results"]]
    assert len(ids) == len(set(ids)) >= 45
