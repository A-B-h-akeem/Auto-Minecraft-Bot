"""Loads .env, configs/game.yaml and an experiment config into one Config object."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=value lines; values already in the environment win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=\s*([^#]*?)\s*(#.*)?$", line)
        if m and m.group(2) and m.group(1) not in os.environ:
            os.environ[m.group(1)] = m.group(2)


def _expand(value):
    if isinstance(value, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)
    return value


def _flag(value, default: bool) -> bool:
    return default if value in (None, "TODO") else bool(value)


@dataclass
class Config:
    # game (configs/game.yaml)
    minecraft_version: str
    program_timeout_seconds: int
    max_retries_per_task: int
    world_seeds: list[int]
    # experiment
    name: str = "dev"
    model: str = "qwen3:4b-instruct"
    attempt_budget: int | None = None
    use_curriculum: bool = True
    use_skill_library: bool = True
    use_self_correction: bool = True
    planner: str = "llm"  # llm | recipe | none (no plan: the whole task is one step, like Voyager)
    use_body: bool = True  # the reactive body: reflexes, interrupts, rests, survival tasks (the extension, §22)
    reset_world: str = "per_run"
    # services
    llm_url: str = "http://localhost:11434"
    bridge_url: str = "http://127.0.0.1:3000"
    # LLM sampling (logged with every run)
    # Time limit per program: short, so the agent rethinks often. The game's program_timeout_seconds
    # is the upper limit; smelting and multi-block mining steps get more time (Coder.step_timeout_s).
    program_seconds: int = 20
    temperature: float = 0.2
    num_ctx: int = 8192
    num_predict: int = 1536
    keep_alive: str = "30m"
    # Fewer LLM calls (CHANGELOG §40). Off unless the config says so, so the older experiments stay as they were.
    use_step_templates: bool = False  # programs for plan steps come from templates; the LLM only fixes what fails
    curriculum: str = "llm"  # llm | tech_tree (next unfinished item of the tech tree; the LLM only when it's finished)
    llm_output: str = "code"  # what the LLM writes to fix a step: code (JavaScript) | actions (a short JSON list)
    raw: dict = field(default_factory=dict)


# A run without --config: use the model as little as possible (the same switches as configs/experiments/efficient.yaml).
NO_CONFIG = {"planner": "recipe", "curriculum": "tech_tree", "use_step_templates": True, "use_skill_library": False,
             "llm_output": "actions", "num_ctx": 4096, "num_predict": 256, "keep_alive": "5m"}


def load_config(experiment_path: str | Path | None = None) -> Config:
    load_env()
    game = yaml.safe_load((ROOT / "configs" / "game.yaml").read_text())
    exp = yaml.safe_load(Path(experiment_path).read_text()) if experiment_path else dict(NO_CONFIG)
    exp = {k: _expand(v) for k, v in (exp or {}).items()}

    model = exp.get("model") or os.environ.get("DEV_MODEL") or "qwen3:4b-instruct"
    budget = exp.get("attempt_budget")
    planner = exp.get("planner", "llm")
    if planner not in ("llm", "recipe", "none"):
        raise ValueError(f"planner must be 'llm', 'recipe' or 'none', got {planner!r}")
    curriculum = exp.get("curriculum", "llm")
    if curriculum not in ("llm", "tech_tree"):
        raise ValueError(f"curriculum must be 'llm' or 'tech_tree', got {curriculum!r}")
    llm_output = exp.get("llm_output", "code")
    if llm_output not in ("code", "actions"):
        raise ValueError(f"llm_output must be 'code' or 'actions', got {llm_output!r}")
    return Config(
        minecraft_version=os.environ.get("MC_VERSION") or str(game["minecraft_version"]),
        program_timeout_seconds=int(game["program_timeout_seconds"]),
        max_retries_per_task=int(game["max_retries_per_task"]),
        world_seeds=list(game["world_seeds"]),
        name=exp.get("name", "dev"),
        model=model,
        attempt_budget=None if budget in (None, "TODO") else int(budget),
        use_curriculum=_flag(exp.get("use_curriculum"), True),
        use_skill_library=_flag(exp.get("use_skill_library"), True),
        use_self_correction=_flag(exp.get("use_self_correction"), True),
        use_body=_flag(exp.get("use_body"), True),
        planner=planner,
        use_step_templates=_flag(exp.get("use_step_templates"), False),
        curriculum=curriculum,
        llm_output=llm_output,
        num_ctx=int(exp.get("num_ctx") or 8192),
        num_predict=int(exp.get("num_predict") or 1536),
        keep_alive=str(exp.get("keep_alive") or "30m"),
        reset_world=exp.get("reset_world", "per_run"),
        program_seconds=min(int(exp.get("program_seconds") or 20), int(game["program_timeout_seconds"])),
        llm_url=os.environ.get("LOCAL_MODEL_URL") or "http://localhost:11434",
        bridge_url=f"http://127.0.0.1:{os.environ.get('BOT_BRIDGE_PORT', '3000')}",
        raw={"game": game, "experiment": exp},
    )
