import unittest
from types import SimpleNamespace
from unittest.mock import patch
import judge


class TestJudge(unittest.TestCase):
    def test_first_setup(self):
        import tempfile
        import json
        from pathlib import Path

        url = "https://developer.huaweicloud.com/competition/information/123/submission"
        steps = []
        def answer(prompt):
            steps.append("input")
            return "invalid" if steps.count("input") == 1 else url + "/"

        with tempfile.TemporaryDirectory() as folder, patch("judge.sync_playwright"), \
                patch("judge.STATE", Path(folder) / "state"), \
                patch("judge.CONFIG", Path(folder) / "config.json"), \
                patch("judge.login", side_effect=lambda *a: steps.append("login")), \
                patch("builtins.input", side_effect=answer), patch("judge.history", return_value=[]) as history:
            judge.CONFIG.write_text('{"url":"","channel":"msedge"}')
            judge.STATE.touch()
            with patch("sys.argv", ["judge", "login"]):
                judge.main()
            self.assertEqual(json.loads(judge.CONFIG.read_text())["url"], url)
            with patch("sys.argv", ["judge", "list"]):
                judge.main()
            self.assertEqual(steps, ["login", "input", "input"])
            self.assertEqual(history.call_args.args[1], url)

    def test_score_log(self):
        import tempfile
        import json
        from pathlib import Path

        args = SimpleNamespace(command="wait", id="2", timeout=10, interval=1)
        row = dict(id="2", name="a.zip", score=0, status="completed", message="success")
        with tempfile.TemporaryDirectory() as folder, patch("judge.display"):
            root = Path(folder)
            with patch.object(judge, "CONFIG", root / "mcp/config.json"):
                self.assertEqual(judge.watch(None, "https://example.org/42/submission", [row], args), 0)
            event = json.loads((root / "runs/42/events.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(event["score"], 0)
            self.assertEqual(event["id"], "2")

    def test_records(self):
        rows = [{"id": k, "name": "a.zip"} for k in "123"]
        self.assertIsNone(judge.identify(rows[:1], {"1"}, "a.zip"))
        self.assertEqual(judge.identify(rows[:2], {"1"}, "a.zip"), "2")
        with self.assertRaises(ValueError):
            judge.identify(rows, {"1"}, "a.zip")

    def test_result(self):
        args = SimpleNamespace(command="wait", id="2", timeout=10, interval=1)
        row = dict(id="2", name="a.zip", score=0, status="completed", message="success")
        with patch("judge.display"):
            self.assertEqual(judge.watch(None, "", [row], args), 0)
            row["message"] = "internal_error"
            self.assertEqual(judge.watch(None, "", [row], args), 1)

    def test_offline_upload(self):
        with judge.sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            page = browser.new_page()
            page.set_content("""<button onclick="document.querySelector('input').click()">上传作品</button>
                                <input type=file hidden>""")
            judge.upload(page, judge.CONFIG, {"upload_button": "上传作品"})
            self.assertEqual(page.locator("input").evaluate("e=>e.files[0].name"), "config.json")
            browser.close()

    def test_history(self):
        url = "https://developer.huaweicloud.com/competition/information/1300000410/submission"
        with judge.sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            page = browser.new_page()
            def route(r):
                if "get-competition-works" in r.request.url:
                    r.fulfill(json={"results": [{"id": 1, "name": "test.zip"}]})
                else:
                    r.fulfill(content_type="text/html", body="<script>fetch('/get-competition-works/?a=1')</script>")
            page.route("**/*", route)
            self.assertEqual(judge.history(page, url)[0]["id"], "1")
            page.route(url, lambda r: r.fulfill(content_type="text/html", body="""
                <div class="tiny-grid__body-wrapper"><table><tr>
                <td>a.zip</td><td>stage</td><td>2026-12-18 12:34:56</td>
                <td>0</td><td>success</td></tr></table></div>"""))
            self.assertEqual(judge.history(page, url)[0]["status"], "completed")
            page.route(url, lambda r: r.fulfill(content_type="text/html", body='<meta charset="utf-8">您尚未登录'))
            with self.assertRaises(judge.LoginRequired):
                judge.history(page, url)
            browser.close()

    def test_login_callback(self):
        url = "https://developer.huaweicloud.com/competition/information/1300000410/submission"
        with judge.sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            page = browser.new_page()
            def route(r):
                if "auth.huaweicloud.com" in r.request.url:
                    body = f"<script>setTimeout(()=>location.href='{url}',500)</script>"
                else:
                    body = '<meta charset="utf-8"><div>赛事介绍</div>'
                r.fulfill(content_type="text/html", body=body)
            page.route("**/*", route)
            self.assertEqual(judge.login(page, url).url, url)
            browser.close()
