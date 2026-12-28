import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from sample import sample


class FakeLLM:
    """本地的 OpenAI 兼容接口，按顺序返回预设内容。"""

    def __init__(self):
        self.requests = []
        self.responses = []
        self.handler = None
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                if fake.responses:
                    content = fake.responses.pop(0)
                elif fake.handler:
                    content = fake.handler(body)
                else:
                    content = sample()
                if callable(content):
                    content = content(body)
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False)
                data = json.dumps({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"


@pytest.fixture
def fake_llm(monkeypatch, tmp_path):
    f = FakeLLM()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BIZFLOW_API_KEY", "test-key")
    monkeypatch.setenv("BIZFLOW_BASE_URL", f.url)
    monkeypatch.setenv("BIZFLOW_MODEL", "test-model")
    monkeypatch.setenv("BIZFLOW_VISION", "0")
    yield f
    f.server.shutdown()
