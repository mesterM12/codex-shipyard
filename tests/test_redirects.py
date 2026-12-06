"""Exercise the real HTTP redirect path with synthetic keys and loopback only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import threading
import unittest
import urllib.error


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/codex-shipyard"
loader = importlib.machinery.SourceFileLoader("codex_shipyard_redirects", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
wrapper = importlib.util.module_from_spec(spec)
previous = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    loader.exec_module(wrapper)
finally:
    sys.dont_write_bytecode = previous


class RedirectTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        requests = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                if self.path.startswith("/redirect/"):
                    status = int(self.path.rsplit("/", 1)[1])
                    self.send_response(status)
                    # A different hostname exercises the original cross-host leak.
                    self.send_header("Location", f"http://localhost:{self.server.server_port}/target")
                    self.end_headers()
                    return
                body = json.dumps({"data": [{"id": "synthetic-model"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_gateway_redirects_never_send_key_to_destination(self):
        key = "Bearer synthetic-redirect-test-key"
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                self.requests.clear()
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    wrapper._fetch_json(f"{self.url}/redirect/{status}", timeout=5, key=key.removeprefix("Bearer "))
                self.assertEqual(caught.exception.code, status)
                caught.exception.close()
                self.assertEqual(self.requests, [(f"/redirect/{status}", key)])

    def test_catalog_redirects_are_rejected_without_reading_destination(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            wrapper._fetch_json(f"{self.url}/redirect/302", timeout=5)
        self.assertEqual(caught.exception.code, 302)
        caught.exception.close()
        self.assertEqual(self.requests, [("/redirect/302", None)])

    def test_direct_response_preserves_headers_and_parses_json(self):
        result = wrapper._fetch_json(f"{self.url}/models", timeout=5, key="synthetic-key")
        self.assertEqual(result, {"data": [{"id": "synthetic-model"}]})
        self.assertEqual(self.requests, [("/models", "Bearer synthetic-key")])


if __name__ == "__main__":
    unittest.main()
