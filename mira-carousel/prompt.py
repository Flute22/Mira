"""Fill prompt.md so it is ready to send to the AI model.

    python prompt.py --topic "Why AI forgets long chats" --research facts.txt [--posted posted.txt]

Prints the full prompt. From code: from prompt import choose_topic, build, fix
"""
import argparse, json, random, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def pick(topic, count=3):
    """A different few samples for each topic, so Mira learns the style and does not copy one post."""
    files = sorted((ROOT / "samples").glob("*.json"))
    return random.Random(topic.strip().lower()).sample(files, min(count, len(files)))


def build(topic, research, posted="", name="Khushal Sinhmar", theme="paper"):
    if not topic.strip() or not research.strip():
        raise ValueError("topic and research are both needed")
    art = json.loads((ROOT / "illustrations" / "index.json").read_text(encoding="utf-8"))
    bulb = (ROOT / "illustrations" / "lightbulb.svg").read_text(encoding="utf-8")
    values = {
        "NAME": name, "THEME": theme, "TOPIC": topic.strip(), "POSTED": posted.strip() or "nothing yet",
        "RESEARCH": research.replace("</research>", "").strip(),
        "ART": "\n".join(f"- {k}: {v}" for k, v in art.items()),
        "ART_EXAMPLE": re.search(r'filter="url\(#w\)">(.*)</g>', bulb, re.S).group(1),
        "EXAMPLES": "\n\n".join(json.dumps(json.loads(f.read_text(encoding="utf-8")), ensure_ascii=False) for f in pick(topic)),
    }
    # one pass, so a {{TAG}} inside the research is never filled in
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values[m.group(1)], (ROOT / "prompt.md").read_text(encoding="utf-8"))


def choose_topic(found="", posted="", name="Khushal Sinhmar"):
    """The prompt that picks the next topic. found: what research turned up today. posted: past titles, newest first."""
    samples = [json.loads(f.read_text(encoding="utf-8")) for f in sorted((ROOT / "samples").glob("*.json"))]
    ideas = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    values = {
        "NAME": name, "POSTED": posted.replace("</posted>", "").strip() or "nothing yet",
        "FOUND": found.replace("</found>", "").strip() or "nothing today, use the idea list",
        "SAMPLES": "\n".join("- " + re.sub(r"==|\(\(|\)\)|\*", "", s["slides"][0]["title"]) for s in samples),
        "IDEAS": "\n".join(f"- [{i['group']}] {i['topic']}: {i['surprise']}" for i in ideas),
    }
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values[m.group(1)], (ROOT / "topic-prompt.md").read_text(encoding="utf-8"))


def fix(errors):
    """The follow-up message when render.py exits with 1."""
    return f"Some things need fixing:\n{errors.strip()}\n\nKeep everything else the same. Reply with the full corrected JSON only."


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    ap.add_argument("--research", required=True, help="text file with checked facts")
    ap.add_argument("--posted", help="text file with past titles")
    ap.add_argument("--name", default="Khushal Sinhmar")
    ap.add_argument("--theme", default="paper")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(build(a.topic, Path(a.research).read_text(encoding="utf-8"),
                Path(a.posted).read_text(encoding="utf-8") if a.posted else "", a.name, a.theme))
