"""Retrying Gemini and GDELT: busy services and broken answers. No network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mira.agents import agent1_trend_research as a1
from mira.db import Database
from mira.llm import LLMError, ModelGateway, Prompt
from mira.retry import ClassifiedError, FailureClass

PROMPT = Prompt("test.retry", "1.0", "test", "hello")


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "t.sqlite3")


class Flaky:
    provider, model = "gemini", "fake"

    def __init__(self, *errors: Exception) -> None:
        self.errors, self.calls = list(errors), 0

    def generate_json(self, prompt: str, *, temperature: float = 0.4) -> tuple[Any, dict[str, int]]:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"ok": True}, {"input": 1, "output": 1}


def busy() -> ClassifiedError:
    return ClassifiedError(FailureClass.TRANSIENT, "HTTP 503")


def test_busy_and_broken_answers_are_asked_again(db: Database) -> None:
    waits: list[float] = []
    model = Flaky(busy(), LLMError("Model did not return valid JSON"))
    assert ModelGateway(db, model, sleep=waits.append).run(PROMPT) == {"ok": True}
    assert model.calls == 3 and waits == [10.0, 30.0]


def test_it_gives_up_after_three_and_never_retries_a_refused_key(db: Database) -> None:
    model = Flaky(busy(), busy(), busy(), busy())
    with pytest.raises(ClassifiedError) as caught:
        ModelGateway(db, model, sleep=lambda s: None).run(PROMPT)
    assert model.calls == 3 and caught.value.already_retried
    model = Flaky(ClassifiedError(FailureClass.PERMISSION, "bad key"))
    with pytest.raises(ClassifiedError):
        ModelGateway(db, model, sleep=lambda s: None).run(PROMPT)
    assert model.calls == 1


def test_gdelt_waits_past_its_five_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    answers: list[Any] = [ClassifiedError(FailureClass.RATE_LIMITED, "429"), {"articles": []}]

    def fake(url: str, **kwargs: Any) -> Any:
        assert kwargs["retries"] == 1
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(a1, "get_json", fake)
    monkeypatch.setattr(a1.time, "sleep", waits.append)
    assert a1.fetch_gdelt("AI") == [] and waits == [6.0]


def test_a_busy_model_hands_over_to_the_second_one(db: Database) -> None:
    main, other = Flaky(busy()), Flaky()
    other.model = "fake-lite"
    assert ModelGateway(db, main, sleep=lambda s: None, fallback=other).run(PROMPT) == {"ok": True}
    assert main.calls == 1 and other.calls == 1
