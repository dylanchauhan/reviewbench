import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import certifi

from reviewbench.github_client import GitHubClient, ssl_context


def test_create_pull_posts_head_and_base() -> None:
    seen: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            seen["path"] = self.path
            seen["method"] = self.command
            seen["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            payload = json.dumps({"number": 42}).encode("utf-8")
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        client = GitHubClient(token="test-token")
        client.api = f"http://{host}:{port}"
        pull = client.create_pull(
            "owner/sandbox",
            title="Changes abc",
            head="head-abc",
            base="base-abc",
            body="Please review.\n",
        )
    finally:
        server.shutdown()
    assert pull["number"] == 42
    assert seen["method"] == "POST"
    assert seen["path"] == "/repos/owner/sandbox/pulls"
    assert seen["body"]["head"] == "head-abc"
    assert seen["body"]["base"] == "base-abc"


def test_ssl_context_uses_certifi_by_default(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    context = ssl_context()
    assert context.verify_mode.name == "CERT_REQUIRED"
    assert certifi.where()
