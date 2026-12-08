"""Client for the bot bridge (docs/interface.md §1)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class BridgeError(RuntimeError):
    """The bridge itself failed (down, disconnected, or froze). Stop the run; don't retry the task."""


class Bridge:
    def __init__(self, url: str, program_timeout_s: int):
        self.url = url.rstrip("/")
        self.program_timeout_s = program_timeout_s

    def _request(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            payload = e.read().decode(errors="replace")
            if e.code == 409:
                raise BridgeError("Bridge is busy with another program (409)") from e
            raise BridgeError(f"Bridge returned HTTP {e.code}: {payload[:300]}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise BridgeError(f"Bridge not reachable or froze on {path}: {e}") from e

    def health(self) -> dict:
        return self._request("GET", "/health", None, timeout=5)

    def observe(self) -> dict:
        return self._request("GET", "/observe", None, timeout=15)

    def set_body(self, enabled: bool) -> dict:
        """Turn the reactive body on or off for this run (docs/interface.md §1). Off: nothing happens by
        itself, like Voyager's bot (configs/experiments/ext_no_body.yaml)."""
        return self._request("POST", "/body", {"enabled": bool(enabled)}, timeout=10)

    def rest(self, until: str, max_ms: int) -> dict:
        """The body digs in and waits until morning (until="day") or until it has healed ("healed").
        Runs no generated code and uses no attempts (docs/interface.md §1)."""
        return self._request("POST", "/rest", {"until": until, "max_ms": max_ms}, timeout=max_ms / 1000 + 30)

    def execute(self, code: str, task: str = "", timeout_ms: int | None = None) -> dict:
        timeout_ms = timeout_ms or self.program_timeout_s * 1000
        # timeout_ms + 15 s: if no reply by then, the bridge froze (docs/interface.md §3).
        return self._request("POST", "/execute", {"task": task, "code": code, "timeout_ms": timeout_ms},
                             timeout=timeout_ms / 1000 + 15)
