"""Owner: B

Single wrapper for all model calls (Ollama, local). Logs every prompt/response, token counts and timing.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, url: str, model: str, log_path: Path | None = None, temperature: float = 0.2,
                 num_ctx: int = 8192, seed: int | None = None, timeout_s: float = 600,
                 num_predict: int = 1536, keep_alive: str = "30m"):
        self.url = url.rstrip("/")
        self.model = model
        self.log_path = log_path
        # num_predict caps the reply. Real replies are at most ~700 tokens; without a cap, a reply
        # stuck in a loop ran until the context was full (10 min) and ended a run (CHANGELOG §21).
        self.options = {"temperature": temperature, "num_ctx": num_ctx, "num_predict": num_predict}
        if seed is not None:
            self.options["seed"] = seed
        self.timeout_s = timeout_s
        self.keep_alive = keep_alive  # how long Ollama keeps the model in memory after a call
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.seconds = 0.0

    def chat(self, messages: list[dict], purpose: str, json_mode: bool = False, schema: dict | None = None) -> str:
        body = {
            "model": self.model, "messages": messages, "stream": False, "think": False,
            "options": self.options, "keep_alive": self.keep_alive,
        }
        if schema or json_mode:
            body["format"] = schema or "json"  # a JSON schema: Ollama only lets the model write what fits it
        start = time.time()
        req = urllib.request.Request(f"{self.url}/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            raise LLMError(f"Ollama HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from e
        except TimeoutError as e:
            raise LLMError(f"Ollama at {self.url} gave no reply within {self.timeout_s:.0f} s: {e}") from e
        except urllib.error.URLError as e:
            raise LLMError(f"Ollama not reachable at {self.url} (is `ollama serve` running?): {e}") from e
        took = time.time() - start
        text = data.get("message", {}).get("content", "")
        self.calls += 1
        self.prompt_tokens += data.get("prompt_eval_count", 0)
        self.completion_tokens += data.get("eval_count", 0)
        self.seconds += took
        if self.log_path:
            with open(self.log_path, "a") as f:
                f.write(json.dumps({
                    "t": time.strftime("%Y-%m-%dT%H:%M:%S"), "purpose": purpose, "model": self.model,
                    "options": self.options, "messages": messages, "response": text,
                    "prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count"),
                    "done_reason": data.get("done_reason"),
                    "seconds": round(took, 2),
                }) + "\n")
        return text

    def stats(self) -> dict:
        return {"calls": self.calls, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "seconds": round(self.seconds, 1), "cost_usd": 0.0}


def extract_code(text: str) -> str:
    """The first ```javascript block (or the whole reply if there is none)."""
    m = re.search(r"```(?:javascript|js)?[ \t]*\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def extract_json(text: str):
    """Parse JSON from a reply, tolerating ```json fences or text around it."""
    m = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.S)
    candidate = m.group(1) if m else text
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", candidate, re.S)
        if m:
            return json.loads(m.group(1))
        raise
