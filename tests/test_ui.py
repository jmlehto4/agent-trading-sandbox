import http.client
import json
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from sandbox import ui


class ViewerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.events = Path(folder.name) / "events.jsonl"
        self.server = ui.start(folder.name)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = urlsplit(self.server.url)
        self.netloc, self.query = url.netloc, url.query

    def get(self, path, host=None):
        connection = http.client.HTTPConnection(self.netloc, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", path, headers={"Host": host or self.netloc})
        response = connection.getresponse()
        return response, response.read()

    def test_listens_on_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_refuses_without_the_token_or_with_a_foreign_host(self):
        for path in ("/", "/events", "/?token=wrong", "/events?token=%C3%A9"):
            self.assertEqual(self.get(path)[0].status, 403, path)
        self.assertEqual(self.get("/?" + self.query, host="evil.example")[0].status, 403)
        self.assertEqual(self.get("/other?" + self.query)[0].status, 404)
        self.assertEqual(self.get(f"/events?{self.query}&offset=-1")[0].status, 400)

    def test_serves_only_complete_lines(self):
        events = f"/events?{self.query}&offset="
        self.assertEqual(json.loads(self.get(events + "0")[1]), {"lines": [], "offset": 0})
        self.events.write_text('{"a": 1}\n{"b": ')
        first = json.loads(self.get(events + "0")[1])
        self.assertEqual(first, {"lines": ['{"a": 1}'], "offset": 9})
        with self.events.open("a") as f:
            f.write('2}\n')
        self.assertEqual(json.loads(self.get(events + "9")[1])["lines"], ['{"b": 2}'])

    def test_page_has_a_strict_policy_and_never_parses_agent_text_as_html(self):
        response, body = self.get("/?" + self.query)
        policy = response.headers["Content-Security-Policy"]
        nonce = re.search(r"script-src 'nonce-([\w-]+)'", policy)[1]
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe", policy)
        page = body.decode()
        self.assertIn(f'<script nonce="{nonce}">', page)
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "src=\"http"):
            self.assertNotIn(sink, page)
