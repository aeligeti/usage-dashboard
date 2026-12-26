import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import Mock, patch

# The standalone checkout does not include the sibling my-computers project.
device_context = ModuleType("device_context")
device_context.request_device = Mock()
with patch.dict(sys.modules, {"device_context": device_context}):
    from usage_dashboard import server


class StaticTests(unittest.TestCase):
    def test_usage_page_contract(self):
        index = (server.WEB / "index.html").read_text(encoding="utf-8")
        css = (server.WEB / "app.css").read_text(encoding="utf-8")
        app_js = (server.WEB / "app.js").read_text(encoding="utf-8")
        for text in ('class="usage-body"', 'id="computers"', 'role="tablist"',
                     'id="cards"', 'class="board"', "lane", "lane-head", "meters",
                     "hero", "is-tightest", "quota-group", "group-windows", "is-wide", "rememberIdentities(data)"):
            with self.subTest(required=text):
                self.assertIn(text, index)
        for text in ('href="/chat"', "<select", 'id="summary"', 'id="computer"', "Chat always",
                     "details.open", 'class="card-top"', "provider.account", "client_device.name",
                     'class="account"', 'id="next-pick"', '/api/router'):
            with self.subTest(removed=text):
                self.assertNotIn(text, index)
        self.assertIn("body.usage-body", css)
        self.assertIn("100dvh", css)
        self.assertTrue(
            "repeat(auto-fit, minmax(min(220px, 100%), 1fr))" in css,
            "CSS should configure responsive quota grid columns",
        )
        self.assertIn("body.usage-body .quota-group", css)
        self.assertIn("redact", app_js)
        self.assertIn("window.UsageUI", app_js)

    def test_pages_match_disk(self):
        for url, filename in (("/", "index.html"), ("/index.html", "index.html")):
            with self.subTest(url=url):
                self.assertEqual(server.static_file(url),
                                 ("text/html; charset=utf-8", (server.WEB / filename).read_bytes()))

    def test_shared_assets_are_read_per_request(self):
        with TemporaryDirectory() as directory, patch.object(server, "WEB", Path(directory)):
            for filename, kind in (("app.css", "text/css"), ("app.js", "text/javascript")):
                with self.subTest(filename=filename):
                    path = server.WEB / filename
                    path.write_bytes(b"first")
                    self.assertEqual(server.static_file("/" + filename), (kind + "; charset=utf-8", b"first"))
                    path.write_bytes(b"updated")
                    self.assertEqual(server.static_file("/" + filename), (kind + "; charset=utf-8", b"updated"))

    def test_rejected_paths(self):
        for url in ("/chat", "/chat.html", "/vendor/marked.min.js", "", "index.html", "//index.html", "/other.html", "/server.py", "/web/index.html",
                    "/api/device", "/api/usage", "/api/router", "/v1/models", "/app.js/extra",
                    "/../server.py", "/vendor/../app.js", "/vendor/a..js", "/vendor/dir/file.js",
                    "/vendor\\marked.min.js", "/vendor/a\\b.js", "/vendor/file.js/", "/vendor/",
                    "/vendor/file.html", "/vendor/file.JS", "/vendor/a b.js", "/vendor/é.js",
                    "/vendor/%2e%2e.js", "/%2e%2e/server.py", "/vendor/file.js?x=1",
                    "/vendor/a\n.js", "/vendor/file.js\x00"):
            with self.subTest(url=url):
                self.assertIsNone(server.static_file(url))

    def test_missing_files_and_directories_are_rejected(self):
        with TemporaryDirectory() as directory, patch.object(server, "WEB", Path(directory)):
            for url in ("/", "/app.css", "/app.js"):
                with self.subTest(url=url):
                    self.assertIsNone(server.static_file(url))
            (server.WEB / "app.js").mkdir()
            self.assertIsNone(server.static_file("/app.js"))

    def test_symlinks_cannot_escape_web(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            web = root / "web"
            web.mkdir()
            (root / "outside.js").write_bytes(b"outside")
            (web / "app.js").symlink_to(root / "outside.js")
            with patch.object(server, "WEB", web):
                self.assertIsNone(server.static_file("/app.js"))
                (web / "app.css").symlink_to(web / "content")
                (web / "content").write_bytes(b"inside")
                self.assertEqual(server.static_file("/app.css"), ("text/css; charset=utf-8", b"inside"))

    def handler(self, path):
        handler = object.__new__(server.Handler)
        handler.path = path
        handler._send = Mock()
        return handler

    def test_get_serves_static_with_query_and_returns_404(self):
        handler = self.handler("/index.html?view=full")
        handler.do_GET()
        handler._send.assert_called_once_with(200, *server.static_file("/index.html"))
        for url in ("/missing.html", "/chat", "/chat.html", "/api/router", "/v1/models"):
            with self.subTest(url=url):
                handler = self.handler(url)
                handler.do_GET()
                handler._send.assert_called_once_with(404, "text/plain; charset=utf-8", b"Not found")

    def test_api_routes_take_precedence(self):
        computer = next(iter(server.COMPUTERS))
        device = {"name": computer}
        with patch.object(server, "static_file") as static, \
                patch.object(server, "request_device", return_value=device), \
                patch.object(server, "usage_on", return_value={"accounts": []}) as usage:
            for url in ("/api/device", f"/api/usage?computer={computer}&fresh=1"):
                with self.subTest(url=url):
                    handler = self.handler(url)
                    handler.do_GET()
                    status, kind, body = handler._send.call_args.args
                    self.assertEqual((status, kind), (200, "application/json; charset=utf-8"))
                    self.assertEqual(json.loads(body)["client_device"], device)
            usage.assert_called_once_with(computer, fresh=True)
            static.assert_not_called()

    def test_post_does_not_serve_static(self):
        with patch.object(server, "static_file") as static:
            for url in ("/app.js", "/api/chat", "/v1/chat/completions"):
                with self.subTest(url=url):
                    handler = self.handler(url)
                    handler.do_POST()
                    handler._send.assert_called_once_with(404, "text/plain; charset=utf-8", b"Not found")
            static.assert_not_called()


if __name__ == "__main__":
    unittest.main()
