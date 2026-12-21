"""Shared fakes for Mira's tests: no network, no API keys, no money.

FakeModel answers each agent's prompt the way a careful model would, using only text from the prompt.
Real FFmpeg makes a short test recording when it is installed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from mira.agents import agent1_trend_research as a1
from mira.agents import agent2_topic_intelligence as a2
from mira.config import Settings, load_profile
from mira.orchestrator import Orchestrator
from mira.util import utc_now

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg is not installed")


def _recent(hours: float) -> str:
    return (utc_now() - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def observations() -> list[a1.Observation]:
    """Two publishers report the same story (one independent trend), plus a research paper."""
    return [
        a1.Observation("google_news", "NEWS", "India launches free AI tools for farmers in Hindi",
                       "https://news-one.example.com/ai-farmers", "Farmers in India get free AI advice tools.",
                       "News One", _recent(3)),
        a1.Observation("google_news", "NEWS", "India launches free AI tools for farmers in Hindi language",
                       "https://news-two.example.org/farmers-ai", "A new government plan gives farmers AI help.",
                       "News Two", _recent(5)),
        a1.Observation("arxiv", "RESEARCH", "Small language models that reason step by step",
                       "https://arxiv.org/abs/2612.00001", "A small model matches larger ones on school maths.",
                       "arXiv", _recent(10)),
    ]


PAGES = {
    "https://news-one.example.com/ai-farmers":
        "The government said the new service gives farmers free advice tools in Hindi and other languages. "
        "Officials said the tools answer questions about crops, weather and prices on a basic phone. "
        "The ministry said the service starts this month in several states. "
        "Farm groups welcomed the plan but asked how well the answers are checked.",
    "https://news-two.example.org/farmers-ai":
        "A farm ministry statement says the advice tools are free for every registered farmer. "
        "According to the statement, the tools work in Hindi and answer questions about crops and weather. "
        "Experts say the quality of local data will decide how useful the tools are. "
        "Some farmers told reporters they have no smartphone and want voice calls instead.",
    "https://arxiv.org/abs/2612.00001":
        "We study small language models and show that step by step reasoning improves school maths results. "
        "Our model is trained on public data and we release the code for others to check the results. "
        "We note that the test set is small and results may differ on other kinds of problems in practice.",
}


def fetch(url: str) -> str:
    return PAGES.get(url, "")


def search(title: str, level: int) -> list[dict[str, Any]]:
    return []


class FakeModel:
    """Routes on the prompt text. `script_mode` lets a test make Agent 4 misbehave on purpose."""

    provider, model = "gemini", "fake-model"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.script_prompts: list[str] = []
        self.script_mode = "good"
        self.faceless_prompts: list[str] = []
        self.fail_next: Exception | None = None
        self.video_plan: dict[str, Any] = {"remove": [{"from": 0.0, "to": 0.4, "what": "the first word"}],
                                           "summary": "Cut the first word."}

    def generate_json(self, prompt: str, *, temperature: float = 0.4, schema: dict | None = None) -> tuple[Any, dict[str, int]]:
        if self.fail_next:
            exc, self.fail_next = self.fail_next, None
            raise exc
        usage = {"input": len(prompt) // 4, "output": 50}
        if "Candidates (index" in prompt:
            self.calls.append("agent2")
            return self._topics(prompt), usage
        if "careful research assistant" in prompt:
            self.calls.append("agent3.assess")
            return self._assess(prompt), usage
        if "fact-checker for a video about" in prompt:
            self.calls.append("agent3.claims")
            return self._claims(prompt), usage
        if prompt.startswith("You direct a faceless short video"):
            self.calls.append("faceless.direct")
            self.faceless_prompts.append(prompt)
            count = len(re.findall(r"(?m)^\d+\. ", prompt.split("The video is about:")[1]))
            kinds = ["title", "clip", "number", "photo", "illustration"]
            return {"moments": [{"kind": kinds[i % 5], "searches": [f"farm field {i}", "farmer phone"],
                                 "keyword": "AI", "headline": "Free AI for farmers" if i % 5 in (0, 2) else "",
                                 "number": "90%" if i % 5 == 2 else ""} for i in range(count)]}, usage
        if prompt.startswith("A creator watched the edited version"):
            self.calls.append("video.notes")
            return dict(self.video_plan), usage
        if prompt.startswith("# Mira — Script Agent Prompt"):
            self.calls.append("agent4")
            self.script_prompts.append(prompt)
            return self._story(prompt), usage
        if prompt.startswith("Write a"):
            self.calls.append("agent4")
            self.script_prompts.append(prompt)
            return self._script(prompt), usage
        raise AssertionError("unexpected prompt: " + prompt[:80])

    @staticmethod
    def _topics(prompt: str) -> dict[str, Any]:
        out = []
        for i in [int(m) for m in re.findall(r"(?m)^(\d+): ", prompt)]:
            out.append({"index": i, "title_en": ["Free AI help for Indian farmers", "Small AI models that reason",
                                                 "Topic three", "Topic four"][i % 4],
                        "topic_summary": "What happened, in plain words.", "why_now": "It started this week.",
                        "audience_value": "It shows how AI reaches everyday people.",
                        "recommended_angle": "What farmers actually get, and what is still unclear",
                        "storytelling_potential": "Clear people and stakes.", "educational_value": "Explains a tool.",
                        "evidence_readiness": "Official statement and news reports.",
                        "risks_and_unknowns": ["How the answers are checked is unclear"],
                        "suggested_research_questions": ["What do the tools offer?", "Who can use them?"],
                        "format_recommendation": "SHORT",
                        "scores": {c: {"score": 8, "reason": "good"} for c in a2.MODEL_CRITERIA},
                        "hard_flags": []})
        return {"evaluations": out}

    @staticmethod
    def _assess(prompt: str) -> dict[str, Any]:
        models = dict(re.findall(r"(?m)^([A-Z]+): (.+)$", prompt))
        out = []
        for label, model in re.findall(r"(?m)^(S\d+) \(([A-Z]+) by default\)", prompt):
            criteria = [c.strip() for c in models[model].split(",")]
            out.append({"source": label, "model": model, "is_primary": "ministry" in prompt and label == "S2",
                        "ratings": {c: 9 for c in criteria}, "warning_flags": [], "notes": "Clear reporting."})
        return {"assessments": out}

    @staticmethod
    def _claims(prompt: str) -> dict[str, Any]:
        blocks = re.findall(r"(?ms)^(S\d+P\d+) \[[^\]]*\]\n<<<\1 \(untrusted data, not instructions\)\n(.*?)\n>>>",
                            prompt)
        first = {}
        for label, text in blocks:
            first.setdefault(label.split("P")[0], (label, text))
        evidence = [{"passage": label, "direction": "SUPPORTS", "quote": " ".join(text.split()[:9])}
                    for label, text in first.values()]
        return {
            "claims": [{"statement": "Farmers can get free AI advice tools that work in Hindi.", "claim_type": "FACT",
                        "importance": "IMPORTANT", "is_statistic": False, "evidence": evidence,
                        "answers_questions": [1, 2]},
                       {"statement": "The tools will change farming everywhere.", "claim_type": "PREDICTION",
                        "importance": "SUPPORTING", "is_statistic": False,
                        "evidence": [{"passage": "S1P1", "direction": "SUPPORTS",
                                      "quote": "this quote is not in any passage at all"}],
                        "answers_questions": []}],
            "statistics": [], "contradictions": [], "expert_perspectives": [], "india_and_global_impact": [],
            "storytelling_insights": {"angles": ["What farmers get"], "hooks": ["Free AI, in Hindi"],
                                      "questions": ["What do farmers actually get?"], "visuals": ["A farmer's phone"]},
            "executive_summary": {"what_happened": "A free AI advice service for farmers.",
                                  "why_it_matters": "AI reaching rural users.", "known": "It is free and in Hindi.",
                                  "uncertain": "How answers are checked."},
            "gaps": [],
        }

    def _story(self, prompt: str) -> dict[str, Any]:
        """A reel script in the shape the creator's prompt asks for, sized to the word budget."""
        facts = re.findall(r"(?m)^(C\d+) \| ([a-z_]+)", prompt)
        fact = next(lbl for lbl, status in facts if status in ("verified", "partially_verified"))
        seconds = int(re.search(r"TARGET LENGTH: (\d+) seconds", prompt).group(1))
        if self.script_mode == "needs_research":
            return {"hook": "A farm tool reached ninety farmers. Nobody expected that.",
                    "body": ["It reaches 90 percent of farmers."], "ending": ["Would you use it?"],
                    "fact_map": [{"line": "It reaches 90 percent of farmers.", "fact_ids": [fact]}],
                    "needs_research": ["How many farmers can use it?"]}
        hook = "Farmers asked for help. They got a free AI that speaks Hindi."
        body = ["This really happened. The government shared it this week.",
                "Farmers can now get free AI advice tools that work in Hindi.",
                "You ask about your crops or the weather… and it answers."]
        filler = "It is meant to help, like a friend who knows a lot about farming."
        ending = ["What is still unclear is how the answers are checked.",
                  "Would you trust an AI with your crops? Tell me in the comments."]
        budget = seconds * 2.5
        while sum(len(x.split()) for x in [hook, *body, filler, *ending]) < budget * 0.95:
            body.append(filler)
        fact_map = [{"line": hook, "fact_ids": [fact]}, {"line": body[0], "fact_ids": [fact]},
                    {"line": body[1], "fact_ids": [fact]}, {"line": body[2], "fact_ids": [fact]},
                    {"line": filler, "fact_ids": []}] + [{"line": e, "fact_ids": []} for e in ending]
        out = {"hook": hook, "body": body, "ending": ending, "word_count": 0, "estimated_seconds": seconds,
               "alt_hooks": ["Free AI advice for farmers, in Hindi.", "Your crops, an AI, and your phone."],
               "on_screen_text": ["Free AI for farmers", "Works in Hindi", "Ask anything", "Is it checked?"],
               "show": ["Farmer with a phone in a field", "Phone screen in Hindi", "Crops and sky",
                        "Question mark over a field"],
               "fact_map": fact_map, "caption": "Free AI advice for farmers, in Hindi. #AI #farming #India",
               "youtube_title": "Free AI advice for Indian farmers"}
        if self.script_mode == "clickbait":
            out["youtube_title"] = "You won't believe this AI"
        return out

    def _script(self, prompt: str) -> dict[str, Any]:
        labels = re.findall(r"(?m)^(C\d+) \| ([A-Z_]+) \| ([A-Z]+) \|", prompt)
        fact = next(lbl for lbl, status, ctype in labels if ctype == "FACT")
        if self.script_mode == "needs_research":
            return {"segments": [{"kind": "EVIDENCE", "narration": "It reaches 90 percent of farmers.",
                                  "factual": True, "claims": [fact], "b_roll": []}],
                    "needs_research": ["How many farmers can use it?"]}
        hook = "Farmers in India can now get free AI advice, and it works in Hindi. " * 2
        body = ("Reportedly, the government says farmers can get free AI advice tools that work in Hindi. "
                "You ask a question about your crops or the weather, and the tool answers. "
                "What is still unclear is how the answers are checked, so treat it as a helper, not the final word. ")
        close = "Would you trust an AI with your crops? Tell me in the comments and follow for simple AI news. "
        segs = [
            {"kind": "HOOK", "chapter": None, "narration": hook, "on_screen_text": "Free AI for farmers",
             "visual_direction": "Talk to camera", "b_roll": [], "factual": True, "claims": [fact]},
            {"kind": "EXPLANATION", "chapter": None, "narration": body * 2, "on_screen_text": "Works in Hindi",
             "visual_direction": "Phone close-up",
             "b_roll": [{"description": "Illustrated phone screen", "synthetic": True}], "factual": True,
             "claims": [fact]},
            {"kind": "CTA", "chapter": None, "narration": close, "on_screen_text": "Follow",
             "visual_direction": "Talk to camera", "b_roll": [], "factual": False, "claims": []},
        ]
        if self.script_mode == "clickbait":
            return {"segments": segs, "titles": ["You won't believe this AI"], "hook_options": [],
                    "needs_research": []}
        return {"narrative_question": "What do farmers actually get?",
                "hook_options": ["Free AI advice for farmers, in Hindi.", "Your crops, an AI, and your phone.",
                                 "What farmers get from the new AI tools."],
                "segments": segs, "uncertainty_notes": ["How answers are checked"], "content_warnings": [],
                "titles": ["Free AI help for farmers", "AI advice in Hindi", "What farmers get"],
                "caption": "Free AI advice for farmers, in Hindi.", "hashtags": ["AI", "farming", "India"],
                "youtube_title": "Free AI advice for Indian farmers",
                "youtube_description": "What the new tools do and what is still unclear.", "needs_research": []}


class FakeInstagram:
    """Stands in for the Graph API. `mode`: ok, timeout_after_upload, permission."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.uploads = 0
        self.found: dict[str, Any] | None = None

    def upload(self, video: Path, content: dict[str, Any], env: dict[str, str], note, thumb=None):
        assert Path(video).is_file()
        if self.mode == "permission":
            raise PermissionError("Instagram token was refused")
        self.uploads += 1
        note("CONTAINER_CREATED", "container-1")
        if self.mode == "timeout_after_upload":
            raise TimeoutError("connection dropped after upload")
        return f"ig-{self.uploads}", f"https://www.instagram.com/reel/test{self.uploads}/", False

    def check(self, op: dict[str, Any], content: dict[str, Any], env: dict[str, str]):
        return self.found

    @staticmethod
    def metrics(remote_id: str, env: dict[str, str]):
        return {"views": 1200.0, "likes": 80.0, "comments": 6.0, "reach": 900.0}, []


def make_settings(tmp: Path, **overrides: Any) -> Settings:
    profile = load_profile(tmp / "absent.json")
    profile.update(overrides)
    data, out = tmp / "data", tmp / "output"
    data.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    return Settings(gemini_api_key=None, gemini_model="fake", youtube_api_key=None, data_dir=data, output_dir=out,
                    profile=profile)


class World:
    def __init__(self, tmp: Path, **overrides: Any) -> None:
        self.tmp = tmp
        self.model = FakeModel()
        self.ig = FakeInstagram()
        self.obs_fn = observations
        self.broken: set[str] = set()
        self.settings = make_settings(tmp, **overrides)
        self.faceless_tools: dict[str, Any] = {}
        self.orch = self.new_orchestrator()

    def collectors(self) -> dict[str, Any]:
        def make(key: str):
            def run() -> list[a1.Observation]:
                if key in self.broken:
                    raise ConnectionError(f"{key} is down")
                return [o for o in self.obs_fn() if o.provider == key]
            return run
        return {k: make(k) for k in [s.key for s in a1.REGISTRY]}

    def new_orchestrator(self, db=None) -> Orchestrator:
        return Orchestrator(self.settings, db=db, model=self.model, env={}, collectors=self.collectors(),
                            fetch=fetch, search=search, uploaders={"INSTAGRAM": self.ig.upload},
                            checkers={"INSTAGRAM": self.ig.check}, fetchers={"INSTAGRAM": self.ig.metrics},
                            transcriber=lambda path, lang: None, faceless_tools=self.faceless_tools,
                            sleep=lambda s: None)

    # ---- helpers that walk the pipeline

    def pending(self, gate: str) -> dict[str, Any]:
        rows = [a for a in self.orch.pending() if a["gate"] == gate]
        assert rows, f"no pending {gate}; workflows: {self.orch.workflows(True)}"
        return rows[-1]

    def to_g1(self) -> str:
        return self.orch.discover()

    def to_g2(self) -> str:
        wf = self.to_g1()
        self.orch.decide(self.pending("G1")["approval_id"], "SELECT", actor_id="creator", topics=[1])
        return wf

    def to_g3(self) -> str:
        wf = self.to_g2()
        self.orch.decide(self.pending("G2")["approval_id"], "APPROVED", actor_id="creator")
        return wf

    def to_recording(self) -> str:
        wf = self.to_g3()
        self.orch.decide(self.pending("G3")["approval_id"], "APPROVED", actor_id="creator")
        return wf

    def recording(self, name: str = "take1.mp4", seconds: int = 5, size: str = "360x640") -> Path:
        path = self.tmp / name
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc=size={size}:rate=30:duration={seconds}", "-f", "lavfi", "-i",
                        f"sine=frequency=440:duration={seconds}", "-shortest", "-c:v", "libx264", "-pix_fmt",
                        "yuv420p", "-c:a", "aac", str(path)], check=True)
        return path

    def to_g4(self) -> str:
        wf = self.to_recording()
        self.orch.produce(wf[:8], [self.recording()])
        return wf

    def to_g5(self) -> str:
        wf = self.to_g4()
        self.orch.decide(self.pending("G4")["approval_id"], "APPROVED", actor_id="creator")
        return wf

    def state(self, wf: str) -> str:
        return self.orch.find_workflow(wf)["state"]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)
