"""Turn mined viral videos into a batch of new hooks, using Claude."""
import json
import os
import re

MODEL = os.environ.get("HOOKMINE_MODEL", "claude-opus-5")

SYSTEM = """You are a short-form video hook writer. You study hooks that already \
went viral and write new ones for a given topic.

A hook is the first 1-3 seconds of a video: what is said or shown on screen before \
the viewer decides to scroll. Rules:
- 3 to 14 words. Spoken out loud, not written like a headline.
- Front-load the tension: contradiction, stakes, a number, a callout, an open loop.
- No hashtags, no emoji, no "in this video", no "let's dive in".
- Never invent a statistic or claim the creator cannot back up. If a hook needs a \
number, use a placeholder like [X] so the user fills it in.
- Vary the angle across the batch. Do not write 20 versions of one idea.

Angles to draw from: contrarian take, mistake/warning, result reveal, us-vs-them, \
curiosity gap, direct callout, before/after, insider secret, cost/time reveal, \
listicle open, question, confession, myth-bust, urgency, demonstration.

Return ONLY a JSON array. Each item:
{"hook": str, "angle": str, "why": str (<=15 words, why it stops the scroll),
 "inspired_by": str (title of the mined video it borrows structure from, or "")}"""


def _client():
    import anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    return anthropic.Anthropic()


def _parse_json_array(text):
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        raise ValueError("model did not return a JSON array")
    return json.loads(m.group(0))


def generate(topic, mined, count=30, tone="", platform_target="tiktok/reels/shorts"):
    """mined: list of rows from mine.py. Returns list of hook dicts."""
    from mine import spoken_hook

    examples = []
    for r in mined[:40]:
        examples.append(
            {
                "title": spoken_hook(r),
                "platform": r.get("platform"),
                "views": r.get("views"),
                "views_per_day": r.get("views_per_day"),
            }
        )

    user = json.dumps(
        {
            "topic": topic,
            "target_platform": platform_target,
            "tone": tone or "natural, confident, no hype",
            "how_many_hooks": count,
            "real_videos_that_performed": examples,
        },
        ensure_ascii=False,
    )

    msg = _client().messages.create(
        model=MODEL,
        max_tokens=4000,
        system=SYSTEM,
        messages=[
            {
                "role": "user",
                "content": f"Write {count} hooks for this brief. Study the real videos "
                f"for structure and pacing, then write for the topic:\n{user}",
            }
        ],
    )
    text = "".join(b.text for b in msg.content if b.type == "text")
    hooks = _parse_json_array(text)
    return [h for h in hooks if isinstance(h, dict) and h.get("hook")]


def patterns(mined, count=12):
    """Extract reusable hook templates from what was mined (no topic, just structure)."""
    from mine import spoken_hook

    titles = [spoken_hook(r) for r in mined[:50] if spoken_hook(r)]
    msg = _client().messages.create(
        model=MODEL,
        max_tokens=2000,
        system="You reverse-engineer viral video hooks into reusable templates. "
        'Return ONLY a JSON array of {"template": str with [BRACKETED] slots, '
        '"angle": str, "seen_in": int (how many of the given titles use it)}.',
        messages=[
            {
                "role": "user",
                "content": f"Find the {count} most reusable hook templates in these real "
                "video titles/openings:\n" + json.dumps(titles, ensure_ascii=False),
            }
        ],
    )
    text = "".join(b.text for b in msg.content if b.type == "text")
    return _parse_json_array(text)
