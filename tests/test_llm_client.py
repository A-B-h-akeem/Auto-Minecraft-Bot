"""The LLM client caps reply length, so a reply stuck in a loop can't run for 10 minutes (CHANGELOG §21)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from agent.llm.client import LLMClient


def test_reply_length_is_capped_and_sent_to_ollama():
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            out = json.dumps({"message": {"content": "ok"}, "eval_count": 2, "done_reason": "stop"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    client = LLMClient(f"http://127.0.0.1:{server.server_port}", "m")
    assert client.chat([{"role": "user", "content": "hi"}], "code") == "ok"
    server.server_close()
    assert seen["options"]["num_predict"] == 1536
