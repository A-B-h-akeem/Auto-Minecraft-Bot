"""A plan is a list of Steps. Every step is checkable from the inventory or nearby blocks."""

from __future__ import annotations

from dataclasses import asdict, dataclass

ACTIONS = ("mine", "craft", "smelt", "place", "kill", "obtain")  # obtain: the whole task (planner: none)


@dataclass
class Step:
    action: str               # mine | craft | smelt | place | kill
    item: str                 # what the bot should end up with (place: the block placed)
    count: int = 1
    source: str | None = None  # mine: block to mine; smelt: input item; kill: mob
    fuel: str | None = None    # smelt only
    origin: str = "plan"       # plan (from the planner) | repair (inserted by the recipe planner)

    def text(self) -> str:
        if self.action == "mine":
            extra = f" (drops {self.item})" if self.source and self.source != self.item else ""
            return f"mine {self.count} {self.source or self.item}{extra}"
        if self.action == "craft":
            return f"craft {self.count} {self.item}"
        if self.action == "smelt":
            return f"smelt {self.count} {self.source} into {self.item} using {self.fuel} as fuel"
        if self.action == "place":
            return f"place a {self.item} on the ground near the bot"
        if self.action == "kill":
            return f"kill {self.source} until you have {self.count} more {self.item}"
        return f"{self.action} {self.count} {self.item}"

    def primitive(self) -> str:
        if self.action == "obtain":
            return "any of them (this is the whole task: gather, craft and smelt what it needs)"
        return {"mine": "mineBlock", "craft": "craftItem", "smelt": "smeltItem",
                "place": "placeItem", "kill": "killMob"}[self.action]

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def key(self) -> tuple:
        return (self.action, self.item, self.source)


def merge_adjacent(steps: list[Step]) -> list[Step]:
    """Join back-to-back identical mine/craft steps (e.g. two 'mine oak_log' in a row)."""
    out: list[Step] = []
    for s in steps:
        prev = out[-1] if out else None
        if prev and s.action in ("mine", "craft", "kill") and prev.key() == s.key():
            prev.count += s.count
        else:
            out.append(Step(**s.to_dict()))
    return out


# A furnace makes one item in ~10 s and programs run at most 60 s, so "smelt 8 raw_iron" can never finish in
# one program. In §24 such a step failed 5 times in a row while the ingots piled up inside the furnace.
MAX_SMELT_PER_STEP = 4


def split_long_steps(steps: list[Step]) -> list[Step]:
    """Split smelt steps too big for one program into steps of at most MAX_SMELT_PER_STEP."""
    out: list[Step] = []
    for s in steps:
        if s.action != "smelt" or s.count <= MAX_SMELT_PER_STEP:
            out.append(s)
            continue
        left = s.count
        while left > 0:
            n = min(MAX_SMELT_PER_STEP, left)
            out.append(Step(s.action, s.item, n, s.source, s.fuel, s.origin))
            left -= n
    return out
