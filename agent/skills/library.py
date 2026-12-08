"""Owner: C

Stores verified skills, removes duplicates, retrieves the few most relevant for a task.

A skill is the code that completed one plan step (e.g. "mine 3 dark_oak_log"), saved only after the
verifier confirmed it. Each skill is written to skills/library/<name>.js as one async function, which the
bot loads before every program so generated code can call it; skills/library/index.json holds metadata.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from agent.config import ROOT

LIBRARY_DIR = ROOT / "skills" / "library"


def skill_name(step) -> str:
    words = [step.action] + re.split(r"[_\s]+", step.source if step.action == "mine" and step.source else step.item)
    return words[0] + "".join(w.capitalize() for w in words[1:] if w)


class SkillLibrary:
    def __init__(self, directory: Path = LIBRARY_DIR, enabled: bool = True):
        self.dir = directory
        self.enabled = enabled
        self.index_path = self.dir / "index.json"
        self.skills: dict[str, dict] = {}
        if self.index_path.exists():
            self.skills = json.loads(self.index_path.read_text())

    def names(self) -> set[str]:
        return set(self.skills) if self.enabled else set()

    def add(self, step, code: str, task: str) -> str | None:
        """Save code that the verifier confirmed. Same step type -> one skill (the newest working code)."""
        if not self.enabled:
            return None
        name = skill_name(step)
        body = "\n".join("  " + line for line in code.strip().splitlines())
        prev = self.skills.get(name, {})
        self.skills[name] = {
            "name": name, "description": step.text(), "action": step.action, "item": step.item,
            "source": step.source, "code": code.strip(), "task": task,
            "verified_count": prev.get("verified_count", 0) + 1,
            "created": prev.get("created", time.strftime("%Y-%m-%dT%H:%M:%S")),
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"{name}.js").write_text(f"// {step.text()} (verified {self.skills[name]['verified_count']}x)\n"
                                             f"async function {name} () {{\n{body}\n}}\n")
        self.index_path.write_text(json.dumps(self.skills, indent=2))
        return name

    def retrieve(self, step, k: int = 2) -> list[dict]:
        """Most relevant skills: same action and item first, then shared words."""
        if not self.enabled or not self.skills:
            return []
        words = set(re.split(r"[_\s]+", f"{step.action} {step.item} {step.source or ''}")) - {""}

        def score(s):
            exact = s["action"] == step.action and s["item"] == step.item
            same_action = s["action"] == step.action
            overlap = len(words & set(re.split(r"[_\s]+", f"{s['action']} {s['item']} {s.get('source') or ''}")))
            return (exact, same_action, overlap)

        ranked = sorted(self.skills.values(), key=score, reverse=True)
        return [s for s in ranked if score(s)[2] > 0][:k]
