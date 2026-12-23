"""Exercise real CSS layout without credentials, a server, or browser packages."""
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


WEB = Path(__file__).resolve().parents[1] / "usage_dashboard" / "web"
CHROME = shutil.which("google-chrome") or shutil.which("chromium")


@unittest.skipUnless(CHROME, "Chrome is required for responsive layout checks")
class ResponsiveTests(unittest.TestCase):
    def test_dashboard_and_chat_fit_viewports(self):
        windows = [{"label": f"{family} models · {period}", "remaining_percent": 73.45,
                    "reset_in_seconds": 18000,
                    "detail": "Models within this group: " + "Long model name " * 30}
                   for family in ("Gemini", "Claude and GPT", "Additional")
                   for period in ("Weekly limit remaining", "Five hour limit remaining")]
        usage = {"fetched_at": "2026-11-16T00:00:00Z", "providers": [
            {"name": "Codex", "plan": "Plus", "ok": True, "windows": windows[:2]},
            {"name": "Grok", "plan": "Pro", "ok": True, "windows": windows[:1]},
            {"name": "Antigravity", "plan": "Existing subscription", "ok": True,
             "windows": windows, "notes": ["UnbrokenDiagnostic" * 40]},
        ]}
        device = {"default_computer": "desktop", "computers": [
            {"id": "desktop", "label": "Desktop workstation"},
            {"id": "laptop", "label": "Laptop computer with a long name"}]}
        catalog = {"models": [{"id": "model", "display_name": "Model " * 20}],
                   "pools": [{"remaining_percent": 73.45, "models": ["LongModelName" * 30]}] * 5}
        mock = f"""<script>
        window.fetch = async (url) => ({{ok: true, json: async () =>
          url.includes('/api/device') ? {json.dumps(device)} :
          url.includes('/api/router') ? {json.dumps(catalog)} : {json.dumps(usage)} }});
        </script>"""
        frames = []
        cases = [(320, 740), (390, 844), (768, 1024), (900, 700), (1440, 900), (844, 390)]
        for page in ("index.html", "chat.html"):
            source = (WEB / page).read_text()
            source = re.sub(r'<link[^>]*>', '', source)
            source = re.sub(r'<script src="[^"]+"></script>', '', source)
            source = source.replace('</head>', '<style>' + (WEB / 'app.css').read_text() + '</style>' +
                                    mock + '<script>' + (WEB / 'app.js').read_text() + '</script></head>')
            for width, height in cases:
                frames.append(f'<iframe title="{page}:{width}x{height}" style="width:{width}px;height:{height}px;border:0" srcdoc="{html.escape(source, quote=True)}"></iframe>')
        measure = """<script>setTimeout(() => {
          const results = [...document.querySelectorAll('iframe')].map(frame => {
            const doc = frame.contentDocument, width = frame.contentWindow.innerWidth;
            const bad = [...doc.querySelectorAll('.lane,.meters,.quota-group,.pool,.composer,.chat-controls')]
              .filter(node => {const r = node.getBoundingClientRect(); return r.left < -1 || r.right > width + 1})
              .map(node => node.className);
            return {case: frame.title, width, overflow: doc.documentElement.scrollWidth > width, bad,
                    rendered: !!doc.querySelector('.lane:not(.skeleton),.pool')};
          });
          const output = document.createElement('pre'); output.id = 'results';
          output.textContent = JSON.stringify(results); document.body.replaceChildren(output);
        }, 1000);</script>"""
        with TemporaryDirectory() as directory:
            fixture = Path(directory) / 'responsive.html'
            fixture.write_text('<!doctype html><html><body>' + ''.join(frames) + measure + '</body></html>')
            run = subprocess.run([CHROME, '--headless', '--no-sandbox', '--disable-gpu',
                                  '--disable-dev-shm-usage', '--no-first-run',
                                  '--user-data-dir=' + directory + '/profile',
                                  '--dump-dom', '--virtual-time-budget=1500', fixture.as_uri()],
                                 capture_output=True, text=True, timeout=25)
        if run.returncode and 'Operation not permitted' in run.stderr:
            self.skipTest('Chrome is blocked by this execution sandbox')
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        match = re.search(r'<pre id="results">(.*?)</pre>', run.stdout, re.S)
        self.assertIsNotNone(match, run.stdout[-1000:])
        results = json.loads(html.unescape(match.group(1)))
        self.assertEqual(len(results), 12)
        for result in results:
            with self.subTest(viewport=result['case']):
                self.assertTrue(result['rendered'], result)
                self.assertFalse(result['overflow'], result)
                self.assertEqual(result['bad'], [], result)


if __name__ == '__main__':
    unittest.main()
