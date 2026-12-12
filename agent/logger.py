"""Run logs (README rule: every run logs its model, settings and seed).

logs/<run_id>/
  run.json             config, model, seed, start time, git-free versions
  llm.jsonl            every prompt and response (written by LLMClient)
  attempts/NNNN.json   every /execute Action + Result, plus the verifier's verdict (docs/interface.md §5)
  attempts.jsonl       one line per attempt (without the big observation), for quick analysis
  tasks.jsonl          one line per task: plan, outcome, attempts used
  summary.json         totals at the end of the run
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

from agent.config import ROOT


class RunLogger:
    def __init__(self, run_id: str, root: Path = ROOT / "logs"):
        self.dir = root / run_id
        (self.dir / "attempts").mkdir(parents=True, exist_ok=True)
        self.n = 0

    @property
    def llm_path(self) -> Path:
        return self.dir / "llm.jsonl"

    def write_json(self, name: str, data) -> None:
        (self.dir / name).write_text(json.dumps(data, indent=2, default=str))

    def _append(self, name: str, row: dict) -> None:
        with open(self.dir / name, "a") as f:
            f.write(json.dumps(row, default=str) + "\n")

    def attempt(self, task, step, attempt, code, problems, result, verified, reason, source="llm") -> None:
        self.n += 1
        row = {"n": self.n, "t": time.strftime("%Y-%m-%dT%H:%M:%S"), "task": task, "step": step.to_dict(),
               "step_text": step.text(), "attempt": attempt, "source": source, "static_problems": problems,
               "executed": result is not None, "verified": verified, "reason": reason}
        if result is not None:
            row |= {"success": result["success"], "error": result["error"], "duration_ms": result["duration_ms"],
                    "inventory_delta": result["inventory_delta"]}
        full = row | {"action": {"task": f"{task} / {step.text()}", "code": code}, "result": result}
        (self.dir / "attempts" / f"{self.n:04d}.json").write_text(json.dumps(full, indent=2, default=str))
        self._append("attempts.jsonl", row | {"code": code})
        status = "OK " if verified else ("ERR" if result is not None else "CHK")
        print(f"    [{status}] attempt {attempt}: {reason[:140]}", flush=True)

    def task(self, row: dict) -> None:
        self._append("tasks.jsonl", row)
