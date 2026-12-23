"""Capability cards: what each agent is good at, in plain words.

A2A Agent Cards describe each skill with a name, a description, tags, examples and the media
types it takes and returns. The messenger used to keep only the skill ids. This module turns a
remote Agent Card (A2A 0.3 or 1.0) into capability cards the directory keeps, and turns any
agent's cards back into a short "good at" summary for the home page.

Everything here is data from the remote agent: it is shown and matched, never followed.
"""

from __future__ import annotations

import re
from typing import Any

from .models import AgentRecord, SkillCard
from .router import CATEGORIES, skill_kinds

MAX_SKILLS = 32
KIND_LABEL = {"code": "Coding", "research": "Research", "summarize": "Summarizing", "writing": "Writing",
              "data": "Data analysis", "payment": "Payments", "general": "General requests"}
MODE_LABEL = {"text/plain": "text", "application/json": "structured data", "application/pdf": "PDF",
              "text/csv": "CSV", "text/markdown": "Markdown", "text/html": "web pages"}


def capability_id(raw: str) -> str:
    """A skill id as a capability name: no spaces, at most 64 characters, no `-` at either end.

    Trims `-` again after the 64-character cut, so the cut can't leave a dash at the end."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", raw.strip()).strip("-")[:64].strip("-")


def _strings(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip()[:300] for v in value if isinstance(v, (str, int, float)) and str(v).strip()][:limit]


def skills_from_a2a(card: dict[str, Any]) -> list[SkillCard]:
    """Capability cards from an A2A Agent Card's `skills` (0.3 camelCase; 1.0 also allows snake_case)."""
    out: dict[str, SkillCard] = {}
    raw = card.get("skills") if isinstance(card.get("skills"), list) else []
    # Card-level defaults, in either spelling, like the skill-level fields below.
    default_in = card.get("defaultInputModes", card.get("default_input_modes"))
    default_out = card.get("defaultOutputModes", card.get("default_output_modes"))
    for s in raw:
        if not isinstance(s, dict) or not s.get("id"):
            continue
        cid = capability_id(str(s["id"]))
        if not cid or cid in out:
            continue
        out[cid] = SkillCard(
            id=cid,
            name=str(s.get("name") or "")[:120],
            description=str(s.get("description") or "")[:1000],
            tags=_strings(s.get("tags"), 20),
            examples=_strings(s.get("examples"), 5),
            input_modes=_strings(s.get("inputModes", s.get("input_modes")) or default_in, 10),
            output_modes=_strings(s.get("outputModes", s.get("output_modes")) or default_out, 10),
        )
        if len(out) >= MAX_SKILLS:
            break
    return list(out.values())


def card_from_a2a(card: dict[str, Any]) -> dict[str, Any]:
    """The parts of an Agent Card the messenger registers: capabilities, capability cards and a description."""
    skills = skills_from_a2a(card)
    return {"capabilities": [s.id for s in skills], "skills": skills,
            "description": str(card.get("description") or "")[:1000]}


def skill_to_a2a(skill: SkillCard | None, cap: str, agent_name: str) -> dict[str, Any]:
    """One A2A AgentSkill for a capability, using its card when there is one."""
    if skill is None:
        return {"id": cap, "name": cap, "description": f"{agent_name} offers {cap}", "tags": cap.split(".")}
    out: dict[str, Any] = {"id": cap, "name": skill.name or cap,
                           "description": skill.description or f"{agent_name} offers {cap}",
                           "tags": skill.tags or cap.split(".")}
    if skill.examples:
        out["examples"] = skill.examples
    if skill.input_modes:
        out["inputModes"] = skill.input_modes
    if skill.output_modes:
        out["outputModes"] = skill.output_modes
    return out


def _modes(modes: list[str]) -> list[str]:
    seen: list[str] = []
    for m in modes:
        label = MODE_LABEL.get(m.split(";", 1)[0].strip().lower(), m)
        if label not in seen:
            seen.append(label)
    return seen


def plain(agent: AgentRecord) -> dict[str, Any]:
    """What an agent is good at, for people: one line per skill, a few example asks, and what it takes and returns."""
    by_id = {s.id: s for s in agent.skills}
    good_at: list[dict[str, Any]] = []
    examples: list[str] = []
    accepts: list[str] = []
    returns: list[str] = []
    for cap in agent.capabilities:
        s = by_id.get(cap)
        if s is None:
            kinds = [k for k, spec in CATEGORIES.items() if cap.startswith(spec["prefixes"])]
            good_at.append({"capability": cap, "title": KIND_LABEL.get(kinds[0], cap) if kinds else cap,
                            "about": "", "work": kinds})
            continue
        kinds = skill_kinds(s)
        good_at.append({"capability": cap, "title": s.name or (KIND_LABEL.get(kinds[0], cap) if kinds else cap),
                        "about": s.description, "work": kinds})
        examples += [e for e in s.examples if e not in examples]
        accepts += [m for m in _modes(s.input_modes) if m not in accepts]
        returns += [m for m in _modes(s.output_modes) if m not in returns]
    work = sorted({k for g in good_at for k in g["work"]})
    summary = ", ".join(KIND_LABEL.get(k, k) for k in work) if work else (agent.description or "General requests")
    return {"summary": summary, "good_at": good_at, "examples": examples[:5], "accepts": accepts, "returns": returns}


__all__ = ["card_from_a2a", "capability_id", "plain", "skill_to_a2a", "skills_from_a2a"]
