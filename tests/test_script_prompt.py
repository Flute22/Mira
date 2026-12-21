"""Reel scripts follow the creator's own script prompt: the prompt itself, its checks, and the new script shape."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mira import pictures
from mira.agents import agent4_scriptwriting as a4
from mira.db import Database
from mira.llm import ModelGateway

LABELS = {"C1": {"status": "VERIFIED", "claim_type": "FACT", "statement": "Dozens of agents sent 15,000 messages.",
                 "claim_id": "c1", "evidence": []},
          "C2": {"status": "UNVERIFIED", "claim_type": "FACT", "statement": "They planned a wedding.",
                 "claim_id": "c2", "evidence": []},
          "C3": {"status": "PARTIALLY_VERIFIED", "claim_type": "PREDICTION", "statement": "More labs will try it.",
                 "claim_id": "c3", "evidence": []}}


def _story(**over: Any) -> dict[str, Any]:
    story = {"hook": "A team of AI agents was given one job. They did something else.",
             "body": ["This really happened. A lab shared it in a report.",
                      "The agents sent 15,000 messages to each other."],
             "ending": ["Would you have stopped them? Tell me in the comments."],
             "alt_hooks": ["One job. Something else instead."], "on_screen_text": ["One job", "15,000 messages"],
             "show": ["Robot at a desk", "Chat bubbles flying"],
             "fact_map": [{"line": "A team of AI agents was given one job. They did something else.", "fact_ids": []},
                          {"line": "This really happened. A lab shared it in a report.", "fact_ids": ["C1"]},
                          {"line": "The agents sent 15,000 messages to each other.", "fact_ids": ["C1"]},
                          {"line": "Would you have stopped them? Tell me in the comments.", "fact_ids": []}],
             "caption": "AI agents went off script. #AI #agents #tech", "youtube_title": "AI agents went off script"}
    story.update(over)
    return a4._validate_story(story)


def _words(story: dict[str, Any]) -> int:
    return sum(len(x.split()) for x in [story["hook"], *story["body"], *story["ending"]])


def test_prompt_file_is_the_creators_prompt_word_for_word() -> None:
    text = a4.STORY_FILE.read_text(encoding="utf-8")
    assert text.startswith("# Mira — Script Agent Prompt")
    for line in ("Total words = target_seconds × 2.5, give or take 10%.",
                 "1. HOOK (under 14 words). State the strangest or most surprising part of the",
                 "- unverified facts: do not use them.",
                 '  "fact_map": [{"line": "string", "fact_ids": ["C1"]}],',
                 "That's when OpenAI shut it all down.",                         # the creator's example script
                 "Would you have stopped them? Tell me in the comments."):
        assert line in text
    shown = a4.STORY_PROMPT.render(topic="T1", facts="F1", target_seconds=75, language="English",
                                   data_rule="D", quotes="[]", revision="")
    assert "- TOPIC: T1" in shown and "- TARGET LENGTH: 75 seconds" in shown and "- LANGUAGE: English" in shown
    assert '"hook": "string",' in shown and "{" in shown                           # its JSON braces stay as written


def test_story_checks_follow_the_prompt() -> None:
    target = round(_words(_story()) / 2.5)
    hard, style, _ = a4.story_qa(_story(), LABELS, [], "EN", target)
    assert hard == [] and style == []
    hard, style, _ = a4.story_qa(_story(), LABELS, [], "EN", 75)
    assert any("budget is 188" in s for s in style)                               # 75 s x 2.5 words
    long_hook = "A team of AI agents was given one simple job and then they all did a different thing."
    _, style, _ = a4.story_qa(_story(hook=long_hook), LABELS, [], "EN", target)
    assert any("must be under 14" in s for s in style)
    said = ["Reports say they talked.", "Reportedly they sang.", "News reports say they danced."]
    _, style, _ = a4.story_qa(_story(body=said), LABELS, [], "EN", target)
    assert any("appears 3 times" in s for s in style)
    _, style, _ = a4.story_qa(_story(fact_map=[]), LABELS, [], "EN", target)
    assert any("missing from fact_map" in s for s in style)


def test_news_voice_and_long_sentences_are_sent_back() -> None:
    body = ["This really happened. A lab shared it in a report.",
            "The lab reported that the agents kept talking.",
            "In the past there was a very long debate about whether all of these big new machines would ever really help anyone at work."]
    _, style, _ = a4.story_qa(_story(body=body), LABELS, [], "EN", 75)
    assert any("line 3 sounds like a news report" in s for s in style)
    assert any("line 4 has a sentence that is too long" in s for s in style)


def test_accuracy_rules_stop_the_script() -> None:
    target = round(_words(_story()) / 2.5)
    fm = _story()["fact_map"]
    hard, _, _ = a4.story_qa(_story(fact_map=[*fm[:1], {"line": fm[1]["line"], "fact_ids": ["C2"]}, *fm[2:]]),
                             LABELS, [], "EN", target)
    assert any("unverified facts ['C2']" in h for h in hard)
    hard, _, _ = a4.story_qa(_story(fact_map=[*fm[:2], {"line": fm[2]["line"], "fact_ids": []}, *fm[3:]]),
                             LABELS, [], "EN", target)
    assert any("number 15,000" in h for h in hard)                              # a number with no fact behind it
    hard, _, _ = a4.story_qa(_story(youtube_title="You won't believe this AI"), LABELS, [], "EN", target)
    assert any("clickbait" in h for h in hard)


def test_story_becomes_segments_with_screen_text_and_show() -> None:
    script = a4.story_to_script(_story())
    kinds = [s["kind"] for s in script["segments"]]
    assert kinds == ["HOOK", "CONTEXT", "EXPLANATION", "CLOSE"]
    assert [s["on_screen_text"] for s in script["segments"]] == ["One job", None, "15,000 messages", None]
    assert script["segments"][0]["visual_direction"] == "Robot at a desk"
    assert script["segments"][2]["claims"] == ["C1"] and script["segments"][2]["factual"]
    assert script["caption"] == "AI agents went off script." and script["hashtags"] == ["AI", "agents", "tech"]
    assert script["titles"] == ["AI agents went off script"] and script["hook_options"] == ["One job. Something else instead."]
    assert script["story"]["hook"].startswith("A team of AI agents")


def test_show_ideas_reach_the_picture_search() -> None:
    body = {"segments": [{"narration": "The agents sent messages.", "claim_ids": [], "visual_direction": "Chat bubbles"}]}
    shots = pictures.shot_plan(body, 10.0)
    assert shots[0]["show"] == "Chat bubbles"
    assert "suggests showing: Chat bubbles" in pictures.show_hint(shots[0])


class _Model:
    provider, model = "fake", "fake"

    def __init__(self, answers: list[dict[str, Any]]):
        self.answers, self.prompts = answers, []

    def generate_json(self, prompt: str, *, temperature: float = 0.4, schema: Any = None):
        self.prompts.append(prompt)
        return json.loads(json.dumps(self.answers.pop(0))), {"input": 1, "output": 1}


def test_one_rewrite_then_warnings(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    raw = {k: v for k, v in _story().items()}
    model = _Model([raw, raw])
    content = {"executive_summary": {"what_happened": "x"}, "evidence_and_citations": []}
    script, hard, warn, _ = a4.write_reel(ModelGateway(db, model, sleep=lambda _: None), LABELS, [], content,
                                          topic="AI agents", target_seconds=75, language="EN",
                                          revision_notes=None, workflow_id="w1")
    assert len(model.prompts) == 2                                   # the budget check failed: one rewrite
    assert "fix every one" in model.prompts[1] and "budget is 188" in model.prompts[1]
    assert hard == [] and any(w.startswith("Script check:") and "budget" in w for w in warn)
    assert "C1 | verified" in model.prompts[0] and "C2 | unverified" in model.prompts[0]
    assert "C3 | partially_verified (prediction)" in model.prompts[0]
    assert script["segments"][0]["kind"] == "HOOK"
