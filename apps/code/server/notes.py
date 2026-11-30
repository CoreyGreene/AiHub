"""read_notes: a model reading its own earlier turns in this conversation (its GUID's record in history/).

A conversation keeps everything: each question with its settings, and each answer with its thinking, the steps it
took (files read, checks run), what it changed and the loop check's verdicts. Carrying a conversation on gives the
model only the questions and answers (jobs._conversation), so a follow-up like "why did you change that?" had only
what it said, not what it thought. With read_notes it looks at its notes when it needs them, a page at a time,
instead of the whole record in front of it (the user, 2026-11-29).
"""

import json
import time

from . import history

PAGE = 6000   # characters a page: about 1,500 tokens
PARTS = ("question", "thinking", "answer", "steps", "changes", "settings", "loop_checks")

DEFINITION = {"type": "function", "function": {
    "name": "read_notes",
    "description": "Read your own notes from the earlier turns of this conversation: what you were asked, what you "
                   "thought, the steps you took, what you changed and answered. Start with action \"list\" to see "
                   "the turns, then \"read\" one part of a turn (a page at a time), or \"search\" all of them for "
                   "words. Use it when asked about an earlier answer, before you answer.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "read", "search"]},
        "turn": {"type": "integer", "description": "For read: the turn's number, from list"},
        "part": {"type": "string", "enum": list(PARTS), "description": "For read: which part of the turn"},
        "page": {"type": "integer", "description": "For read: the page (1 is the first)"},
        "query": {"type": "string", "description": "For search: the words to look for"}},
        "required": ["action"]}}}


def turns(conv: dict) -> list[dict]:
    """The conversation's turns: [{question, answer}], an answer None while it's still being written."""
    out = []
    for m in conv.get("messages", []):
        if m["role"] == "user":
            out.append({"question": m, "answer": None})
        elif out and out[-1]["answer"] is None:
            out[-1]["answer"] = m
    return [t for t in out if t["answer"] is not None]   # (the question being answered now isn't a note yet)


def earlier_turns(conv_id: str) -> int:
    conv = history.get(conv_id) if conv_id else None
    return len(turns(conv)) if conv else 0


def _part(turn: dict, part: str) -> str:
    q, a = turn["question"], turn["answer"]
    if part == "question":
        return q.get("content", "")
    if part == "thinking":
        return a.get("thinking") or "(no thinking kept for this turn)"
    if part == "answer":
        return a.get("content") or ""
    if part == "steps":
        return "\n".join(f"{n}. {s.get('tool')} {json.dumps(s.get('arguments') or {})[:200]}: {s.get('summary', '')}"
                         + ("" if s.get("ok", True) else " (failed)")
                         for n, s in enumerate(a.get("steps") or [], 1)) or "(no steps)"
    if part == "changes":
        return "\n\n".join(f"{c.get('path')}:\n{c.get('diff', '')}" for c in a.get("changes") or []) or "(no changes)"
    if part == "settings":
        return json.dumps(q.get("settings") or {k: q.get(k) for k in ("folder", "can_edit", "can_run")}, indent=1)
    if part == "loop_checks":
        return "\n".join(f"{c['n']}. {c['minutes']} min in: \"{c['line'][:120]}\": "
                         f"{(c.get('verdict') or 'no second opinion').upper()} {c.get('reason') or c.get('why', '')}"
                         for c in a.get("loop_checks") or []) or "(no loop checks)"
    return ""


def _pages(text: str) -> int:
    return max(1, -(-len(text) // PAGE))


def tool(conv_id: str, arguments: str) -> tuple[str, str, bool]:
    """Run read_notes: (result for the model, summary for the page, ok)."""
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        return "Those arguments aren't JSON.", "arguments not JSON", False
    conv = history.get(conv_id) if conv_id else None
    if conv is None:
        return "This conversation has no notes.", "no notes", False
    all_turns = turns(conv)
    if not all_turns:
        return "This conversation has no earlier turns yet.", "no earlier turns", True
    action = args.get("action") or "list"
    if action == "list":
        lines = [f"Conversation {conv['id']}: {len(all_turns)} earlier turn(s)."]
        for n, t in enumerate(all_turns, 1):
            q, a = t["question"], t["answer"]
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(q.get("time") or a.get("time") or 0))
            thinking = a.get("thinking") or ""
            changed = ", ".join(c.get("path", "").rsplit("/", 1)[-1] for c in a.get("changes") or [])
            lines.append(
                f"\nTurn {n} ({when}, {a.get('model_name') or a.get('model')}, {a.get('status')}):\n"
                f"  asked: {' '.join(q.get('content', '').split())[:300]}\n"
                f"  thinking: {len(thinking):,} characters ({_pages(thinking)} page(s)); "
                f"steps: {len(a.get('steps') or [])}; changed: {changed or 'nothing'}; "
                f"loop checks: {len(a.get('loop_checks') or [])}\n"
                f"  answered: {' '.join((a.get('content') or '').split())[:300]}")
        return "\n".join(lines), f"listed {len(all_turns)} earlier turn(s)", True
    if action == "read":
        try:
            n = int(args.get("turn") or 0)
        except (TypeError, ValueError):
            n = 0
        if not 1 <= n <= len(all_turns):
            return f"There's no turn {args.get('turn')}: the turns are 1 to {len(all_turns)}.", "no such turn", False
        part = args.get("part") or "thinking"
        if part not in PARTS:
            return f"part must be one of: {', '.join(PARTS)}.", "no such part", False
        text = _part(all_turns[n - 1], part)
        pages = _pages(text)
        try:
            page = min(max(int(args.get("page") or 1), 1), pages)
        except (TypeError, ValueError):
            page = 1
        body = text[(page - 1) * PAGE: page * PAGE]
        more = f"\n\n(Page {page} of {pages}: ask for page {page + 1} for more.)" if page < pages else ""
        return (f"Turn {n}, {part}, page {page} of {pages}:\n\n{body}{more}",
                f"turn {n}'s {part}, page {page} of {pages}", True)
    if action == "search":
        query = (args.get("query") or "").strip()
        if not query:
            return "Give the words to look for (query).", "no query", False
        found, low = [], query.lower()
        for n, t in enumerate(all_turns, 1):
            for part in ("question", "thinking", "answer", "steps", "changes"):
                text = _part(t, part)
                at = text.lower().find(low)
                while at >= 0 and len(found) < 15:
                    found.append(f"Turn {n}, {part} (page {at // PAGE + 1}): …"
                                 f"{text[max(0, at - 200): at + len(query) + 200]}…")
                    at = text.lower().find(low, at + len(query) + 200)
        if not found:
            return f"\"{query}\" isn't in your notes.", f"searched notes for \"{query[:40]}\": nothing", True
        return "\n\n".join(found), f"searched notes for \"{query[:40]}\": {len(found)} found", True
    return "action must be list, read or search.", "no such action", False
