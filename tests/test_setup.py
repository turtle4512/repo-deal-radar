#!/usr/bin/env python3
"""新人会碰到的那几条路：.env、AI 接口、来源开关、示例数据、X 命令行工具的约定。不联网。

跑法：python3 tests/test_setup.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import aux_ai  # noqa: E402
import demo  # noqa: E402
import fetch  # noqa: E402
import fetch_deals as fd  # noqa: E402
import radar_config  # noqa: E402
import server  # noqa: E402


class FakeAI(BaseHTTPRequestHandler):
    """假的 OpenAI 兼容接口。answer 是函数：收到请求体，回 (状态码, 响应体, 额外的头)。"""
    answer = None
    seen: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append((self.path, dict(self.headers), body))
        code, out, extra = type(self).answer(body)
        raw = out if isinstance(out, bytes) else json.dumps(out, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in extra.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args):
        pass


def say(text):
    return lambda _body: (200, {"model": "m-real", "choices": [{"message": {"content": text}}]}, {})


class AuxAiTest(unittest.TestCase):
    def setUp(self):
        FakeAI.seen = []
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeAI)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.base = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
        env = mock.patch.dict(os.environ, {"AI_BASE_URL": self.base + "/", "AI_API_KEY": "test-key", "AI_MODEL": "m",
                                           "AI_VISION_MODEL": ""})
        env.start()
        self.addCleanup(env.stop)

    def ask(self, **kw):
        return aux_ai.chat("repo-deal-radar", "text", [{"role": "user", "content": "你好"}], timeout=5, **kw)

    def test_plain_request_and_answer(self):
        FakeAI.answer = staticmethod(say("好"))
        self.assertEqual(self.ask(extra={"thinking": {"type": "disabled"}}, max_tokens=9), {"text": "好", "model": "m-real"})
        path, headers, body = FakeAI.seen[0]
        self.assertEqual((path, headers["Authorization"]), ("/v1/chat/completions", "Bearer test-key"))
        self.assertEqual((body["model"], body["max_tokens"], body["thinking"]), ("m", 9, {"type": "disabled"}))

    def test_no_key_sends_no_auth_header(self):
        FakeAI.answer = staticmethod(say([{"type": "text", "text": "拆开"}, {"type": "text", "text": "的"}]))
        with mock.patch.dict(os.environ, {"AI_API_KEY": ""}):
            self.assertEqual(self.ask()["text"], "拆开的")
        self.assertNotIn("Authorization", FakeAI.seen[0][1])

    def test_errors_are_readable_and_never_show_the_key(self):
        FakeAI.answer = staticmethod(lambda _b: (401, {"error": "bad key test-key"}, {}))
        with self.assertRaises(aux_ai.AuxAIError) as got:
            self.ask()
        self.assertIn("401", str(got.exception))
        self.assertNotIn("test-key", str(got.exception))
        for broken in (b"<html>", {"choices": []}):
            FakeAI.answer = staticmethod(lambda _b, out=broken: (200, out, {}))
            with self.assertRaises(aux_ai.AuxAIError):
                self.ask()

    def test_errors_say_which_setting_to_change(self):
        for code, said, want in ((401, "Incorrect API key provided: test-key.", "AI_API_KEY"),
                                 (404, "The model `m` does not exist", "AI_MODEL"),
                                 (400, "Model Not Exist", "AI_MODEL"),
                                 (404, "Invalid URL (POST /chat/completions)", "AI_BASE_URL"),
                                 (429, "You exceeded your current quota", "额度"),
                                 (429, "Rate limit reached", "DEALS_AI_WORKERS")):
            FakeAI.answer = staticmethod(lambda _b, c=code, m=said: (c, {"error": {"message": m}}, {}))
            with self.assertRaises(aux_ai.AuxAIError) as got:
                self.ask()
            self.assertIn(want, str(got.exception))
            self.assertNotIn("test-key", str(got.exception))
        FakeAI.answer = staticmethod(lambda _b: (400, {"error": {"message": "This model's maximum context length is 8192"}}, {}))
        with self.assertRaises(aux_ai.AuxAIError) as got:
            self.ask()
        self.assertNotIn("型号不对", str(got.exception))
        with mock.patch.dict(os.environ, {"AI_BASE_URL": "http://me:hidden@127.0.0.1:9/v1?k=hidden"}), \
                self.assertRaises(aux_ai.AuxAIError) as got:
            self.ask()
        self.assertIn("连不上", str(got.exception))
        self.assertNotIn("hidden", str(got.exception))

    def test_wrong_key_stops_before_collecting(self):
        FakeAI.answer = staticmethod(lambda _b: (401, {"error": {"message": "bad key test-key"}}, {}))
        with mock.patch.object(fd, "run_round") as run, mock.patch.object(fd, "_acquire_lock", return_value=True), \
                mock.patch.object(fd, "_release_lock"), mock.patch.object(fetch, "log") as log, mock.patch.object(fd, "log", log):
            self.assertEqual(fd.main(), 1)
        run.assert_not_called()
        said = " ".join(str(c.args[0]) for c in log.call_args_list)
        self.assertIn("AI_API_KEY", said)
        self.assertNotIn("test-key", said)

    def test_key_revoked_halfway_is_not_held_against_the_sources(self):
        """半路密钥失效：马上停；换好密钥后这些来源下一轮就能重来，不用等 6 小时。"""
        FakeAI.answer = staticmethod(lambda _b: (401, {"error": {"message": "revoked"}}, {}))
        docs = [fd.make_doc(f"hn:{n}", "hn", "https://news.ycombinator.com/item?id=1", "u", "2026-12-25T08:00:00Z",
                            "Claude Pro free trial " + "x" * 4000, ["https://claude.ai/upgrade"]) for n in range(20)]
        state = {"v": fd.CLUSTER_VERSION, "clusters": {}, "created": {}, "last": {}, "aliases": {}, "alias_at": {}}
        cache = {}
        with mock.patch.object(fd, "log"):
            _items, info = fd.organize(docs, {}, date(2026, 12, 25), state=state, cache=cache, stamp="2026-12-25T09:00:00Z")
        self.assertLessEqual(len(FakeAI.seen), fd.AI_WORKERS)
        self.assertIn("AI_API_KEY", info["exhausted"])
        self.assertEqual(cache["extract"], {})

    def test_redirect_is_not_followed(self):
        FakeAI.answer = staticmethod(lambda _b: (307, {}, {"Location": self.base + "/elsewhere"}))
        with self.assertRaises(aux_ai.AuxAIError):
            self.ask()
        self.assertEqual(len(FakeAI.seen), 1)   # 密钥没有跟着跳转再发一次

    def test_vision_needs_its_own_model(self):
        self.assertTrue(aux_ai.configured("text"))
        self.assertFalse(aux_ai.configured("vision"))
        with self.assertRaises(server.ImageError):
            server.ocr_image("data:image/png;base64,AAAA")

    def test_deals_go_through_the_http_client(self):
        """羊毛雷达从 HTTP 接口拿整理结果，再走一遍核对：原文里没有的产品照样不收。"""
        doc = fd.make_doc("hn:1", "hn", "https://news.ycombinator.com/item?id=1", "u", "2026-12-25T08:00:00Z",
                          "Claude Pro free trial for 7 days", ["https://claude.ai/upgrade"])
        row = {"src": "hn:1", "plan": "Pro", "type": "免费试用", "code": "", "link": 1, "claim": "none"}

        def answer(body):
            if body["messages"][0]["content"].startswith(fd.JUDGE_RULES[:20]):
                return say('{"groups":[]}')(body)
            return say(json.dumps([{**row, "product": "Claude", "offer": "免费试用 7 天"},
                                   {**row, "product": "Kiro", "offer": "原文没提过的产品"}]))(body)
        FakeAI.answer = staticmethod(answer)
        state = {"v": fd.CLUSTER_VERSION, "clusters": {}, "created": {}, "last": {}, "aliases": {}, "alias_at": {}}
        items, info = fd.organize([doc], {}, date(2026, 12, 25), state=state, cache={}, stamp="2026-12-25T09:00:00Z")
        self.assertEqual([it["product"] for it in items], ["Claude"])
        self.assertEqual(info["dropped"], {"product": 1})


class RulesTest(unittest.TestCase):
    """核对规则：码必须在原文里真有，代充合租不收。（错链接、冒牌站、没提过的产品在 test_deals.py。）"""

    @staticmethod
    def check(text, links=("https://claude.ai/upgrade",), **row):
        doc = {"id": "x:1", "platform": "x", "text": text, "links": list(links)}
        return fd.verify_row({"product": "Claude", "offer": "首月免费试用", "type": "优惠码", "link": 1, **row}, doc)

    def test_invented_code_is_removed_and_cannot_stand_alone(self):
        clean, _ = self.check("Claude 首月免费", code="MADEUP123")
        self.assertEqual(clean["code"], "")
        self.assertEqual(self.check("Claude 优惠码在评论区", links=(), link=0, code="MADEUP123"), (None, "no_link"))
        clean, _ = self.check("Claude 优惠码 REAL2026", links=(), link=0, code="real2026")
        self.assertEqual(clean["code"], "REAL2026")

    def test_resellers_are_dropped(self):
        for bad in ("Claude 代充七折", "Claude 合租一个月", "Claude 账号共享"):
            self.assertEqual(self.check("Claude 优惠", offer=bad), (None, "reseller"))
        self.assertEqual(self.check("Claude 优惠", steps=["加群找人代付"]), (None, "reseller"))

    def test_invented_quote_is_never_shown(self):
        """页面把 evidence 当原话显示：不管说的是领到了还是官方公布，原文里没有就去掉。"""
        doc = {"id": "a:1", "platform": "awesome-free-ai-coding", "text": "Claude 首月免费，新用户可用", "verified": True,
               "links": ["https://claude.ai/upgrade"]}
        base = {"product": "Claude", "offer": "首月免费试用", "type": "免费试用", "link": 1}
        for claim in ("received", "official"):
            clean, _ = fd.verify_row({**base, "claim": claim, "evidence": "我刚刚已经成功领到一年会员"}, doc)
            self.assertEqual(clean["evidence"], "")
            if claim == "received":
                self.assertEqual(clean["claim"], "none")   # 原话是编的，不能反过来算成「官方」
        clean, _ = fd.verify_row({**base, "claim": "official", "evidence": "首月免费，新用户可用"}, doc)
        self.assertEqual((clean["claim"], clean["evidence"]), ("official", "首月免费，新用户可用"))

    def test_link_not_in_source_is_dropped(self):
        self.assertEqual(self.check("Claude 首月免费", link=2), (None, "link"))
        self.assertEqual(self.check("Claude 首月免费", link="https://claude.ai/other"), (None, "link"))


class ConfigTest(unittest.TestCase):
    def test_retry_waits_hours_not_days(self):
        self.assertEqual(fd.shift_stamp("2026-12-25T09:00:00Z", fd.RETRY_FAIL_HOURS * 60), "2026-12-25T15:00:00Z")

    def test_env_file(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"T_KEEP": "shell"}):
            path = Path(tmp) / ".env"
            path.write_text("# 注释\nT_KEEP=file\nT_A=plain # 说明\nT_B='带 # 号'\nexport T_C=a#b\nT_EMPTY=\n", encoding="utf-8")
            radar_config.load_env(path)
            self.assertEqual([os.environ.get(k) for k in ("T_KEEP", "T_A", "T_B", "T_C", "T_EMPTY")],
                             ["shell", "plain", "带 # 号", "a#b", None])

    def test_deadline_uses_configured_offset(self):
        self.assertEqual(radar_config.UTC_OFFSET, "+09:00")
        self.assertEqual(fd.day_end("2026-12-01"), "2026-12-01T14:59:59Z")

    def test_only_enabled_sources_run(self):
        ran = []
        ctx = fd.Ctx({}, {})
        with mock.patch.object(fd, "COLLECTORS", (("x", lambda _c: ran.append("x") or []), ("hn", lambda _c: ran.append("hn") or []))), \
                mock.patch.object(fetch, "log"):
            fd.run_collectors(ctx)
        self.assertEqual((ran, ctx.failures), (["hn"], []))   # X 默认关，而且不算「没抓全」


class FirstRunTest(unittest.TestCase):
    """在一份干净的拷贝里真跑脚本。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        for name in ("aux_ai.py", "deal_logos.py", "demo.py", "fetch.py", "fetch_deals.py", "radar_config.py", "config.json"):
            (self.root / name).write_bytes((HERE / name).read_bytes())
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("AI_", "GH_RADAR_", "DEALS_"))}

    def run_fetch(self, code=0):
        got = subprocess.run([sys.executable, str(self.root / "fetch.py")], capture_output=True, text=True, timeout=60,
                             env={**self.env, "PYTHONIOENCODING": "utf-8"}, encoding="utf-8")
        self.assertEqual(got.returncode, code, got.stderr)
        return got.stdout

    def test_all_github_sources_off_and_no_ai_touches_nothing(self):
        cfg = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        for k in cfg["sources"]:
            cfg["sources"][k] = False
        (self.root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        out = self.run_fetch(code=1)
        self.assertIn("GitHub 雷达的来源全关着", out)
        self.assertIn("还没填 AI 接口", out)
        self.assertIn("cp .env.example .env", out)
        self.assertEqual(list((self.root / "public").glob("*.json")) if (self.root / "public").exists() else [], [])

    def test_x_command_contract(self):
        """README 写的 X 命令行约定：随便一个能吐出这种 JSON 的命令都能接上。"""
        tool = self.root / "fake_x.py"
        tool.write_text(
            "import json, sys\n"
            "tw = {'id': '1', 'text': '推荐 https://github.com/example--demo/tool', 'likeCount': 7,\n"
            "      'createdAt': __import__('time').strftime('%a %b %d %H:%M:%S +0000 %Y', __import__('time').gmtime()),\n"
            "      'user': {'screenName': 'demo_account_example_a', 'restId': '9'}}\n"
            "print(json.dumps({'search': {'items': [tw]}, 'user': {'screenName': 'demo_account_example_a', 'name': '示例'},\n"
            "                  'tweet': tw, 'thread': []}[sys.argv[1]]))\n", encoding="utf-8")
        gh = self.root / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(f"#!{sys.executable}\nimport json\nprint(json.dumps({{'full_name': 'example--demo/tool', 'stargazers_count': 3,"
                      " 'description': 'demo', 'language': 'Go'}))\n", encoding="utf-8")
        gh.chmod(0o755)
        self.env["PATH"] = f"{gh.parent}{os.pathsep}{self.env.get('PATH', '')}"
        cfg = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        cfg["sources"] = {name: name == "x" for name in cfg["sources"]}
        cfg["x"]["command"] = [sys.executable, str(tool)]
        (self.root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        # 不联网：头像和仓库图标都指不出去就留空或回远程地址，不影响结果
        self.env.update(http_proxy="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9",
                        HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9")
        self.run_fetch()
        data = json.loads((self.root / "public" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual([it["repo"] for it in data["items"]], ["example--demo/tool"])
        self.assertEqual((data["items"][0]["recommenders"], data["partial"]), (["demo_account_example_a"], False))


class ServerHintTest(unittest.TestCase):
    def test_port_in_use_says_what_to_do(self):
        import socket
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            port = str(busy.getsockname()[1])
            with tempfile.TemporaryDirectory() as tmp:
                got = subprocess.run([sys.executable, str(HERE / "server.py")], capture_output=True, timeout=30, encoding="utf-8",
                                     env={**os.environ, "GH_RADAR_PORT": port, "GH_RADAR_DATA": tmp, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(got.returncode, 1)
        self.assertIn("Ctrl+C", got.stderr)
        self.assertIn("GH_RADAR_PORT=", got.stderr)
        self.assertNotIn("Traceback", got.stderr)

    def test_gh_missing_or_signed_out_says_what_to_do(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(server, "GH", str(Path(tmp) / "gh")), self.assertRaises(server.GhSetupError) as got:
                server.resolve_candidates("example--demo/tool")
            self.assertIn("cli.github.com", str(got.exception))
            gh = Path(tmp) / "gh"
            gh.write_text("#!/bin/sh\necho 'To get started with GitHub CLI, please run:  gh auth login' >&2\nexit 4\n", encoding="utf-8")
            gh.chmod(0o755)
            with mock.patch.object(server, "GH", str(gh)), self.assertRaises(server.GhSetupError) as got:
                server.resolve_candidates("ripgrep")
            self.assertIn("gh auth login", str(got.exception))


class DemoTest(unittest.TestCase):
    def test_demo_data_is_obviously_fake_and_fits_the_page(self):
        repos, deals = demo.repos(), demo.deals()
        rows = server.build_index(repos)
        self.assertEqual(len(rows), repos["count"])
        self.assertEqual(len(server.build_deals_index(deals)), deals["count"])
        web_items = []
        for it in repos["items"]:
            self.assertTrue(it["repo"].startswith("example--demo/") and it["summary"].startswith("【示例】"))
            for tw in it["tweets"]:
                if tw.get("source"):
                    web_items.append(tw)
                    self.assertTrue(tw["url"].split("/")[2].endswith(".example"))
                    self.assertNotIn("likes", tw)
                    self.assertNotIn("text", tw)
        self.assertTrue(web_items)
        self.assertTrue(any(len(r) > 10 and r[10] for r in rows))
        for it in deals["items"]:
            self.assertTrue(it["offer"].startswith("【示例】") and it["claim_url"].split("/")[2].endswith(".example"))
            self.assertTrue(not it["code"] or it["code"].startswith("DEMO-NOT-REAL"))
        self.assertEqual({it["status"] for it in deals["items"]}, {"working", "official", "unverified", "expired"})

    def test_demo_never_starts_a_real_round(self):
        with mock.patch.object(server, "DEMO", True), mock.patch.object(server.subprocess, "Popen") as popen:
            self.assertFalse(server.start_refresh()["running"])
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
