#!/usr/bin/env python3
"""离线验 GitHub 雷达 6 个网页来源、开关、无 AI / 无 gh 兜底与前端卡片渲染。"""
from __future__ import annotations

import copy
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fetch  # noqa: E402
import fetch_deals as deals  # noqa: E402
import radar_config  # noqa: E402
import server  # noqa: E402
from test_deals import JS_STUBS, js_function  # noqa: E402


class _FakeResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class BothSources(unittest.TestCase):
    def _patch(self, cm):
        val = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return val

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._patch(patch.multiple(
            fetch,
            DATA=self.root,
            CACHE=self.root,
            PUBLIC=self.root,
            MEDIA=self.root / "media",
            OUT=self.root / "data.json",
        ))
        self._patch(patch.object(deals, "CACHE", self.root))
        self.addCleanup(fetch.reset_gh_state)
        fetch.reset_gh_state()

    def test_deals_grok_gate_and_duplicate(self):
        tweet = {"id": "123456", "text": "ChatGPT 免费额度 https://chatgpt.com/",
                 "user": {"screenName": "a"}}
        extra = [tweet, dict(tweet, id="223456"), dict(tweet, id="323456", text="今天天晴 https://chatgpt.com/")]
        with patch.object(deals, "X_QUERIES", ["one"]), patch.object(fetch, "search_tweets", return_value=[tweet]), \
                patch.object(fetch, "grok_search_tweets", return_value=extra) as grok, \
                patch.object(deals, "resolve_short_links", return_value={}):
            docs = deals.collect_x(deals.Ctx({}, {}))
        self.assertEqual({d["id"] for d in docs}, {"x:123456", "x:223456"})
        self.assertEqual(len(docs), 2)
        grok.assert_called_once()
        for term in ("中文", "AI", "优惠码", "免费额度", "赠金"):
            self.assertIn(term, grok.call_args.args[1])

    def test_grok_failure_keeps_search(self):
        ctx = deals.Ctx({}, {})
        with patch.object(deals, "X_QUERIES", ["one"]), patch.object(fetch, "search_tweets", return_value=[
                {"id": "123456", "text": "ChatGPT 免费额度 https://chatgpt.com/", "user": {"screenName": "a"}}]), \
                patch.object(fetch, "grok_search_tweets", side_effect=TimeoutError), \
                patch.object(deals, "resolve_short_links", return_value={}):
            self.assertEqual(len(deals.collect_x(ctx)), 1)
        self.assertEqual(ctx.failures, ["grok"])

    def test_grok_off_by_default_and_serialized_when_on(self):
        # 默认配置下 X 和 Grok 都是关的，调用 grok_search_tweets 不应运行任何外部命令
        self.assertFalse(fetch.x_on())
        self.assertFalse(fetch.grok_on())
        with patch.object(fetch, "run_json", side_effect=AssertionError("should not run when off")):
            self.assertEqual(fetch.grok_search_tweets([]), [])

        def run(cmd, timeout):
            if cmd[0] == "fake-x":
                return {"id": cmd[2], "text": "原文"}
            with (fetch.DATA / "grok.lock").open("a") as second:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return {"ok": True, "status_links": [{"url": "https://x.com/i/status/123456"}], "text": "回答"}

        cfg = copy.deepcopy(radar_config.CONFIG)
        cfg["sources"]["x"] = True
        cfg["sources"]["grok"] = True
        with patch.object(radar_config, "CONFIG", cfg), \
                patch.object(fetch, "X_CMD", ["fake-x"]), \
                patch.object(fetch, "GROK_CMD", ["fake-grok"]), \
                patch.object(fetch, "run_json", side_effect=run):
            self.assertEqual([t["text"] for t in fetch.grok_search_tweets([])], ["原文"])

    def test_web_round(self):
        requests = []

        def get(url, **kwargs):
            requests.append(url)
            if "hn.algolia" in url:
                body = json.dumps({"hits": [dict(objectID=str(i), url=u, points=p) for i, (u, p) in enumerate([
                    ("https://github.com/A/B", 20), ("https://github.com/bad/low", 19),
                    ("https://example.org/?url=https://github.com/bad/domain", 60)])]})
            elif "v2ex" in url:
                body = json.dumps([dict(id=42, content="https://github.com/a/b https://github.com/old/alias",
                                        node={"name": "create"})])
            elif url.endswith("weekly/master/README.md"):
                body = "docs/issue-9.md docs/issue-8.md docs/issue-7.md"
            elif url.endswith("issue-9.md"):
                return 503, url, ""
            elif url.endswith("issue-8.md"):
                body = "https://github.com/ruanyf/weekly/issues https://github.com/good/weekly"
            elif url.endswith("README.md"):
                body = "content/HelloGitHub99.md content/HelloGitHub98.md"
            elif url.endswith("HelloGitHub99.md"):
                body = " ".join(f"target=https://github.com/hello/r{i}" for i in range(40))
            else:
                body = "".join(f'<h2><a href="/{r}"></a></h2>' for r in ("a/B", "a/old", "a/cache", "a/new"))
            return 200, url, body

        fetch.write_json(fetch.OUT, {"items": [{"repo": "A/Old", "latest_at": "2000-01-01"}]})
        fetch.write_json(fetch.CACHE / "repos.json", {"a/cache": {}})
        self._patch(patch.object(fetch, "load_settings", return_value={}))
        self._patch(patch.object(fetch, "repo_thumb", return_value=None))
        self._patch(patch.object(fetch, "fetch_user", side_effect=AssertionError))
        self._patch(patch.object(fetch, "ai_ready", return_value=True))
        self._patch(patch.object(fetch, "gh_repo", side_effect=lambda repo: dict(
            repo="A/B" if repo == "old/alias" else repo, stars=1, language="", gh_desc="",
            url="https://github.com/" + repo)))
        self._patch(patch.object(fetch, "ai_enrich", side_effect=lambda batch: {
            i["repo"].lower(): {"summary": "介绍"} for i in batch}))
        with patch.object(deals, "http_get", side_effect=get):
            fetch.fetch_round()
        data = fetch.load_json(fetch.OUT, {})
        self.assertEqual(data["partial_sources"], ["阮一峰周刊"])
        self.assertEqual(data["count"], 33)
        self.assertFalse(any(u.endswith(("issue-7.md", "HelloGitHub98.md")) for u in requests))
        items = {it["repo"].lower(): it for it in data["items"]}
        self.assertEqual(set(items) - {f"hello/r{i}" for i in range(30)}, {"a/b", "a/new", "good/weekly"})
        self.assertEqual(len(items["a/new"]["tweets"]), 1)
        item = items["a/b"]
        self.assertEqual(item["summary"], "介绍")
        self.assertEqual(len(item["tweets"]), 2)
        self.assertEqual({t["source"] for t in item["tweets"]}, {"V2EX", "Hacker News"})
        self.assertTrue(all("likes" not in t and "text" not in t for t in item["tweets"]))
        self.assertFalse(server.passes_min_likes(item, 100, set()))
        self.assertTrue(server.passes_min_likes({**item, "stars": 100}, 100, set()))
        self.assertFalse(server.passes_min_likes({"tweets": [{"likes": 1}], "stars": 500}, 100, set()))
        first = items["good/weekly"]["tweets"][0]
        first["at"] = "2026-01-01T00:00:00Z"
        merged = {"good/weekly": [{"id": "x1"}]}
        with patch.object(deals, "http_get", side_effect=get):
            fetch.add_web_projects(merged, data, {}, [])
        self.assertEqual(merged["good/weekly"][1]["at"], first["at"])
        self.assertNotIn("a/new", merged)

    def test_sources_toggle_individually(self):
        # 6 个网页来源默认全开，X/Grok 默认关；config.json / radar_config 里可以逐个关掉
        for key, _name in fetch.WEB_SOURCES:
            self.assertTrue(radar_config.source_on(key), key)
        self.assertFalse(radar_config.source_on("x"))
        self.assertFalse(radar_config.source_on("grok"))

        for disabled_key, disabled_name in fetch.WEB_SOURCES:
            cfg = copy.deepcopy(radar_config.CONFIG)
            cfg["sources"][disabled_key] = False
            called = []

            def get(url, **kwargs):
                called.append(url)
                if "hn.algolia" in url:
                    return 200, url, json.dumps({"hits": [{"objectID": "1", "url": "https://github.com/hn/one", "points": 25}]})
                if "v2ex" in url:
                    return 200, url, json.dumps([{"id": 1, "content": "https://github.com/v2/one", "node": {"name": "create"}}])
                if url.endswith("weekly/master/README.md"):
                    return 200, url, "docs/issue-2.md docs/issue-1.md"
                if "weekly/master/docs/" in url:
                    return 200, url, "https://github.com/ryf/one"
                if url.endswith("HelloGitHub/master/README.md"):
                    return 200, url, "content/HelloGitHub1.md"
                if "HelloGitHub1.md" in url:
                    return 200, url, "https://github.com/hg/one"
                if "since=daily" in url:
                    return 200, url, '<h2><a href="/day/one"></a></h2>'
                if "since=weekly" in url:
                    return 200, url, '<h2><a href="/week/one"></a></h2>'
                return 404, url, ""

            merged, failures = {}, []
            with patch.object(radar_config, "CONFIG", cfg), patch.object(deals, "http_get", side_effect=get):
                fetch.add_web_projects(merged, {}, {}, failures)
            self.assertEqual(failures, [], disabled_key)
            sources_seen = {tw["source"] for tws in merged.values() for tw in tws}
            self.assertNotIn(disabled_name, sources_seen)
            self.assertEqual(len(sources_seen), len(fetch.WEB_SOURCES) - 1)

    def test_no_ai_uses_original_repo_description(self):
        def get_v2ex(url, **kwargs):
            if "v2ex" in url:
                return 200, url, json.dumps([
                    {"id": 10, "content": "https://github.com/demo/alpha https://github.com/demo/beta",
                     "node": {"name": "create"}},
                ])
            return 404, url, ""

        cfg = copy.deepcopy(radar_config.CONFIG)
        for key, _ in fetch.WEB_SOURCES:
            cfg["sources"][key] = (key == "github-v2ex")
        self._patch(patch.object(radar_config, "CONFIG", cfg))
        self._patch(patch.object(fetch, "load_settings", return_value={}))
        self._patch(patch.object(fetch, "repo_thumb", return_value=None))
        self._patch(patch.dict(os.environ, {"AI_BASE_URL": "", "AI_MODEL": "", "AI_API_KEY": ""}))
        self._patch(patch.object(fetch, "ai_enrich", side_effect=AssertionError("AI should not be called")))
        self._patch(patch.object(fetch, "gh_repo", side_effect=lambda r: {
            "repo": r,
            "url": f"https://github.com/{r}",
            "stars": 88,
            "language": "Python",
            "gh_desc": "Fast local radar for GitHub repos" if r.endswith("alpha") else "",
            "pushed_at": "2026-12-27T00:00:00Z",
            "archived": False,
        }))
        with patch.object(deals, "http_get", side_effect=get_v2ex):
            rc = fetch.fetch_round()
        self.assertEqual(rc, 0)
        data = fetch.load_json(fetch.OUT, {})
        items = {it["repo"].lower(): it for it in data["items"]}
        self.assertEqual(items["demo/alpha"]["summary"], "Fast local radar for GitHub repos")
        self.assertEqual(items["demo/beta"]["summary"], "demo/beta")

    def test_gh_missing_or_unauth_falls_back_to_public_api(self):
        seen_urls = []

        def fake_open(req, timeout=30):
            seen_urls.append(req.full_url)
            name = req.full_url.split("/repos/", 1)[1]
            return _FakeResp({"full_name": name, "stargazers_count": 42, "language": "Go", "description": "Original desc"})

        # 1) 没装 gh -> 自动切 GitHub 公开接口，且后续不再调 gh
        with patch.object(fetch, "GH", str(self.root / "missing-gh")), \
                patch.object(fetch.urllib.request, "urlopen", side_effect=fake_open), \
                patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""}):
            one = fetch.gh_repo("demo/one")
            two = fetch.gh_repo("demo/two")
        self.assertEqual((one["stars"], one["gh_desc"]), (42, "Original desc"))
        self.assertEqual(two["repo"], "demo/two")
        self.assertEqual(seen_urls, ["https://api.github.com/repos/demo/one", "https://api.github.com/repos/demo/two"])

        # 2) 装了 gh 但没登录（exit 4）-> 同样自动切公开接口
        fetch.reset_gh_state()
        seen_urls.clear()
        gh = self.root / "fake-gh"
        gh.write_text("#!/bin/sh\necho 'To get started with GitHub CLI, please run:  gh auth login' >&2\nexit 4\n",
                      encoding="utf-8")
        gh.chmod(0o755)
        with patch.object(fetch, "GH", str(gh)), \
                patch.object(fetch.urllib.request, "urlopen", side_effect=fake_open), \
                patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""}):
            got = fetch.gh_repo("demo/three")
        self.assertEqual(got["repo"], "demo/three")
        self.assertEqual(seen_urls, ["https://api.github.com/repos/demo/three"])

    def test_public_api_rate_limit_explains_next_step_and_exits_zero(self):
        cfg = copy.deepcopy(radar_config.CONFIG)
        for key, _ in fetch.WEB_SOURCES:
            cfg["sources"][key] = (key == "github-v2ex")
        self._patch(patch.object(radar_config, "CONFIG", cfg))
        self._patch(patch.object(fetch, "load_settings", return_value={}))
        self._patch(patch.object(fetch, "repo_thumb", return_value=None))
        self._patch(patch.dict(os.environ, {"AI_BASE_URL": "", "AI_MODEL": "", "GITHUB_TOKEN": "", "GH_TOKEN": ""}))

        # 预先给 demo/cached 放一条缓存，限流时仍应保留它
        fetch.write_json(fetch.CACHE / "repos.json", {
            "demo/cached": {"info": {"repo": "demo/cached", "url": "https://github.com/demo/cached",
                                     "stars": 99, "language": "Rust", "gh_desc": "From cache",
                                     "pushed_at": "", "archived": False}, "at": "2026-12-27T00:00:00Z"}
        })

        def get_v2ex(url, **kwargs):
            if "v2ex" in url:
                return 200, url, json.dumps([{
                    "id": 77,
                    "content": "https://github.com/demo/first https://github.com/demo/cached https://github.com/demo/third",
                    "node": {"name": "create"},
                }])
            return 404, url, ""

        calls = []

        def fake_open(req, timeout=30):
            calls.append(req.full_url)
            if req.full_url.endswith("/demo/first"):
                return _FakeResp({"full_name": "demo/first", "stargazers_count": 12, "language": "Python", "description": "First repo"})
            hdrs = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1893456000"}
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", hdrs,
                io.BytesIO(b'{"message":"API rate limit exceeded"}'),
            )

        logs = []
        with patch.object(fetch, "GH", str(self.root / "missing-gh")), \
                patch.object(fetch.urllib.request, "urlopen", side_effect=fake_open), \
                patch.object(deals, "http_get", side_effect=get_v2ex), \
                patch.object(fetch, "log", side_effect=logs.append):
            rc = fetch.fetch_round()
        self.assertEqual(rc, 0)
        data = fetch.load_json(fetch.OUT, {})
        self.assertTrue(data["partial"])
        self.assertIn("GitHub API 限流", data["partial_sources"])
        repos = {it["repo"].lower(): it for it in data["items"]}
        self.assertIn("demo/first", repos)
        self.assertIn("demo/cached", repos)
        self.assertNotIn("demo/third", repos)
        joined = "\n".join(logs)
        self.assertIn("限流", joined)
        self.assertIn("gh auth login", joined)
        self.assertIn("GITHUB_TOKEN", joined)

    def test_main_without_ai_exits_zero_when_web_sources_run(self):
        with patch.dict(os.environ, {"AI_BASE_URL": "", "AI_MODEL": "", "AI_API_KEY": ""}), \
                patch.object(fetch, "LOCK", self.root / "fetch.lock"), \
                patch.object(fetch, "fetch_round", return_value=0) as rnd, \
                patch.object(fetch, "log"), patch.object(deals, "log"):
            self.assertEqual(fetch.main(), 0)
            rnd.assert_called_once()
            # 单独跑羊毛雷达没配 AI 仍应返回 1
            self.assertEqual(deals.main(), 1)

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_min_likes_threshold_for_web_and_x(self):
        cases = [
            ({"stars": 10, "tweets": [{"source": "V2EX"}]}, 50, [], False),
            ({"stars": 50, "tweets": [{"source": "V2EX"}]}, 50, [], True),
            ({"stars": 0, "tweets": [{"source": "V2EX"}]}, 0, [], True),
            ({"stars": 500, "tweets": [{"handle": "bob", "likes": 10}]}, 50, [], False),
            ({"stars": 1, "tweets": [{"handle": "bob", "likes": 50}]}, 50, [], True),
            ({"stars": 1, "tweets": [{"handle": "alice", "likes": 1}]}, 50, ["alice"], True),
            ({"stars": 60, "tweets": [{"source": "V2EX"}, {"handle": "bob", "likes": 5}]}, 50, [], True),
            ({"stars": 10, "tweets": [{"source": "V2EX"}, {"handle": "bob", "likes": 5}]}, 50, [], False),
        ]
        for it, n, handles, want in cases:
            self.assertEqual(server.passes_min_likes(it, n, set(handles)), want, (it, n, handles))
        html = (fetch.HERE / "public/index.html").read_text(encoding="utf-8")
        js = "\n".join(js_function(html, n) for n in ("maxLikes", "passesMinLikes"))
        js += """
const cases = JSON.parse(process.argv[1]);
console.log(JSON.stringify(cases.map(([it, n, hs]) => passesMinLikes(it, n, hs))));
"""
        got = json.loads(subprocess.check_output(
            ["node", "-e", js, json.dumps([[c[0], c[1], c[2]] for c in cases])], text=True))
        self.assertEqual(got, [c[3] for c in cases])

    def test_magazine_partial_failure_not_swallowed_by_30_cap(self):
        def get(url, **kwargs):
            if url.endswith("weekly/master/README.md"):
                return 200, url, "docs/issue-9.md docs/issue-8.md"
            if url.endswith("issue-9.md"):
                return 503, url, ""
            if url.endswith("issue-8.md"):
                return 200, url, " ".join(f"https://github.com/good/w{i}" for i in range(35))
            return 404, url, ""

        merged, failures = {}, []
        with patch.object(deals, "http_get", side_effect=get):
            fetch.add_web_projects(merged, {}, {}, failures)
        self.assertIn("阮一峰周刊", failures)
        self.assertEqual(len([k for k in merged if k.startswith("good/w")]), 30)

    def test_rename_history_merges_and_invalid_prev_at_safe(self):
        self.assertEqual(list(fetch.web_repos("https://github.com/user-attachments/assets/abc https://github.com/a/b")), ["a/b"])
        # 1) 旧 data.json 的网页条目 at 为空字符串时，不该把整个来源炸掉
        bad_prev = {"items": [{"repo": "a/b", "tweets": [{"id": "web:https://www.v2ex.com/t/42", "source": "V2EX", "at": ""}]}]}

        def get_v2ex(url, **kwargs):
            if "v2ex" in url:
                return 200, url, json.dumps([{"id": 42, "content": "https://github.com/a/b", "node": {"name": "create"}}])
            return 404, url, ""

        merged, failures = {}, []
        with patch.object(deals, "http_get", side_effect=get_v2ex):
            fetch.add_web_projects(merged, bad_prev, {}, failures)
        self.assertNotIn("V2EX", failures)
        self.assertIn("a/b", merged)

        # 2) 历史改名记录在 repo_cache 里：即使本轮只出现新名，也应合并旧名条目且复用 ai_cache
        fetch.write_json(fetch.OUT, {"items": [{
            "repo": "old/alias", "latest_at": "2026-12-27T00:00:00Z", "stars": 100,
            "tweets": [{"id": "x1", "handle": "alice", "likes": 88, "at": "2026-12-27T00:00:00Z"}],
            "tweet_count": 1, "recommenders": ["alice"],
        }]})
        fetch.write_json(fetch.CACHE / "repos.json", {"old/alias": {"info": {"repo": "Brand/Name", "stars": 100}}})
        fetch.write_json(fetch.CACHE / "ai.json", {"old/alias": {"summary": "旧摘要", "points": [], "category": "开发"}})
        self._patch(patch.object(fetch, "load_settings", return_value={}))
        self._patch(patch.object(fetch, "repo_thumb", return_value=None))
        self._patch(patch.object(fetch, "fetch_user", side_effect=AssertionError))
        self._patch(patch.object(fetch, "ai_ready", return_value=True))
        self._patch(patch.object(fetch, "gh_repo", side_effect=lambda r: {
            "repo": "Brand/Name", "stars": 120, "language": "Python", "gh_desc": "", "url": "https://github.com/Brand/Name",
        }))

        def get_new(url, **kwargs):
            if "v2ex" in url:
                return 200, url, json.dumps([{"id": 99, "content": "https://github.com/Brand/Name", "node": {"name": "create"}}])
            return 404, url, ""

        with patch.object(deals, "http_get", side_effect=get_new), \
                patch.object(fetch, "ai_enrich", return_value={"brand/name": {"summary": "新摘要"}}):
            fetch.fetch_round()
        data = fetch.load_json(fetch.OUT, {})
        self.assertEqual([it["repo"] for it in data["items"]], ["Brand/Name"])
        ids = {t["id"] for t in data["items"][0]["tweets"]}
        self.assertEqual(ids, {"x1", "web:https://www.v2ex.com/t/99"})

        # 3) 本轮抓到旧名时，沿用旧名的 ai_cache 不重复调 AI
        fetch.write_json(fetch.CACHE / "ai.json", {"old/alias": {"summary": "旧摘要", "points": [], "category": "开发"}})

        def get_old(url, **kwargs):
            if "v2ex" in url:
                return 200, url, json.dumps([{"id": 100, "content": "https://github.com/old/alias", "node": {"name": "create"}}])
            return 404, url, ""

        with patch.object(deals, "http_get", side_effect=get_old), \
                patch.object(fetch, "ai_enrich", side_effect=AssertionError("should reuse ai_cache")):
            fetch.fetch_round()
        data2 = fetch.load_json(fetch.OUT, {})
        self.assertEqual(data2["items"][0]["summary"], "旧摘要")

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_web_render(self):
        item = {"repo": "a/b", "url": "https://github.com/a/b",
                "tweets": [{"source": "V2EX", "url": "https://www.v2ex.com/t/42", "at": "2026-12-28T01:00:00Z"}]}
        unsafe_item = {"repo": "a/c", "url": "https://github.com/a/c",
                       "tweets": [{"source": "V2EX", "url": "javascript:alert(1)"}]}
        x_item = {"repo": "x/y", "url": "https://github.com/x/y", "recommenders": ["alice"],
                  "tweets": [{"id": "1", "handle": "alice", "likes": 50, "text": "好项目", "at": "2026-12-28T01:00:00Z"}]}
        index = server.build_index({"items": [item, unsafe_item, x_item]})
        html = (fetch.HERE / "public/index.html").read_text(encoding="utf-8")
        # 详情页外链图标必须有显式宽高，点击网页出处不让整行变暗
        self.assertIn(".tweet-head svg{width:13px;height:13px", html)
        self.assertIn(".row:active:has(.web-rec:active){opacity:1;transform:none}", html)
        self.assertIn(".web-rec:active{", html)
        self.assertIn(".tweet-web:active{", html)
        js = JS_STUBS + "\n".join(js_function(html, n) for n in
                                  ("esc", "safeUrl", "expandIndex", "rowHTML", "detailHTML", "rowFavHTML"))
        js += """
const thumbHTML = () => "", fmtStars = () => "1", cleanTweet = String, tweetLink = t => t.url;
const [index, item, unsafeItem, xItem] = JSON.parse(process.argv[1]);
const expanded = expandIndex({items:index}).items;
console.log(JSON.stringify({
  webRow: rowHTML(expanded[0], 0),
  webDetail: detailHTML(item),
  unsafeRow: rowHTML(expanded[1], 1),
  unsafeDetail: detailHTML(unsafeItem),
  xRow: rowHTML(expanded[2], 2),
}));
"""
        out = json.loads(subprocess.check_output(
            ["node", "-e", js, json.dumps([index, item, unsafe_item, x_item])], text=True))
        for result in (out["webRow"], out["webDetail"]):
            self.assertIn('href="https://www.v2ex.com/t/42"', result)
            self.assertIn("V2EX 推荐", result)
            for fake in (" 赞", "@unknown", "看原推"):
                self.assertNotIn(fake, result)
        self.assertIn("tweet-web", out["webDetail"])
        self.assertIn('<span class="dot">·</span>', out["webDetail"])
        # 非法/空链接不得渲染成空 href 的 <a>
        self.assertNotIn('href=""', out["unsafeRow"])
        self.assertNotIn('href=""', out["unsafeDetail"])
        self.assertNotIn("<a ", out["unsafeDetail"].split("推荐来源")[1].split("dfoot")[0])
        # X 卡片样子不变
        self.assertIn("@alice 推荐", out["xRow"])
        self.assertIn("50 赞", out["xRow"])
        self.assertNotIn("web-rec", out["xRow"])

    def _public_only(self, repos, quota):
        """只开 V2EX、没装 gh 的一轮轮抓取：每轮公开接口只给 quota 次。返回 (跑一轮, 本轮请求过的仓库)。"""
        cfg = copy.deepcopy(radar_config.CONFIG)
        for key, _ in fetch.WEB_SOURCES:
            cfg["sources"][key] = (key == "github-v2ex")
        self._patch(patch.object(radar_config, "CONFIG", cfg))
        self._patch(patch.object(fetch, "load_settings", return_value={}))
        self._patch(patch.object(fetch, "repo_thumb", return_value=None))
        self._patch(patch.object(fetch, "ai_ready", return_value=False))
        # 不真去起进程、接口带一点延迟：和真网络一样，4 个线程按排队顺序拿到额度
        self._patch(patch.object(fetch.subprocess, "run", side_effect=FileNotFoundError))
        self._patch(patch.object(fetch, "log"))
        self._patch(patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""}))
        body = json.dumps([{"id": 1, "node": {"name": "create"},
                            "content": " ".join(f"https://github.com/{r}" for r in repos)}])
        self._patch(patch.object(deals, "http_get", side_effect=lambda url, **_: (200, url, body)))
        asked = []
        lock = threading.Lock()

        def fake_open(req, timeout=30):
            name = req.full_url.split("/repos/", 1)[1]
            with lock:                       # fetch_round 是 4 个线程一起问
                asked.append(name)
                used = len(asked)
            time.sleep(0.02)
            if used > quota:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"X-RateLimit-Remaining": "0"},
                                             io.BytesIO(b"rate limit exceeded"))
            return _FakeResp({"full_name": name, "stargazers_count": 1, "description": name})

        self._patch(patch.object(fetch.urllib.request, "urlopen", side_effect=fake_open))

        def round_():
            asked.clear()
            self.assertEqual(fetch.fetch_round(), 0)
            return fetch.load_json(fetch.OUT, {}), list(asked)

        return round_

    def _age_cache(self, hours):
        cache = fetch.load_json(fetch.CACHE / "repos.json", {})
        at = fetch.iso(datetime.now(timezone.utc) - timedelta(hours=hours))
        for entry in cache.values():
            entry["at"] = at
        fetch.write_json(fetch.CACHE / "repos.json", cache)

    def test_rate_limited_rerun_fills_in_the_rest(self):
        repos = [f"demo/r{i}" for i in range(10)]
        round_ = self._public_only(repos, quota=4)
        data, _ = round_()
        self.assertEqual(data["count"], 4)
        self.assertEqual(data["partial_sources"], ["GitHub API 限流"])
        # 缓存放旧了（超过免刷新时间）也一样：没抓到的要排在刷新星数前面
        self._age_cache(24)
        self.assertEqual(round_()[0]["count"], 8)
        self._age_cache(24)
        data, asked = round_()
        self.assertEqual(data["count"], 10)
        self.assertFalse(data["partial"], "项目齐了，只差刷新星数，不该再报没抓全")
        self.assertEqual(data["partial_sources"], [])

    def test_fresh_cache_not_requested_again_without_token(self):
        repos = [f"demo/r{i}" for i in range(10)]
        round_ = self._public_only(repos, quota=100)
        self.assertEqual(round_()[0]["count"], 10)
        _, asked = round_()
        # 模式是在头几次请求里发现的（4 个线程），之后的全用缓存
        self.assertLessEqual(len(asked), 4)
        # 过了免刷新时间照常刷新
        self._age_cache(24)
        self.assertEqual(len(round_()[1]), 10)
        # 带令牌额度够，每轮都刷新
        with patch.dict(os.environ, {"GITHUB_TOKEN": "good"}):
            self.assertEqual(len(round_()[1]), 10)

    def test_expired_token_falls_back_to_anonymous(self):
        headers = []

        def fake_open(req, timeout=30):
            headers.append(req.get_header("Authorization"))
            if req.get_header("Authorization"):
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {},
                                             io.BytesIO(b'{"message":"Bad credentials"}'))
            return _FakeResp({"full_name": req.full_url.split("/repos/", 1)[1], "stargazers_count": 1})

        logs = []
        with patch.object(fetch, "GH", str(self.root / "missing-gh")), \
                patch.object(fetch.urllib.request, "urlopen", side_effect=fake_open), \
                patch.object(fetch, "log", side_effect=logs.append), \
                patch.dict(os.environ, {"GITHUB_TOKEN": "expired", "GH_TOKEN": ""}):
            self.assertEqual((fetch.gh_repo("demo/one") or {}).get("repo"), "demo/one")
            self.assertEqual((fetch.gh_repo("demo/two") or {}).get("repo"), "demo/two")
        self.assertEqual(headers, ["Bearer expired", None, None])
        self.assertEqual(sum("无效或过期" in line for line in logs), 1)

    def test_rate_limit_reset_time_is_local(self):
        epoch = 1893456000
        with patch.object(fetch, "TZ", timezone(timedelta(hours=-11, minutes=-17))):
            hint = fetch._rate_limit_hint(str(epoch))
        self.assertIn(f"预计 {datetime.fromtimestamp(epoch):%H:%M} 恢复", hint)

    def test_no_ai_next_step_after_real_fetch(self):
        with patch.dict(os.environ, {"AI_BASE_URL": "", "AI_MODEL": "", "DEALS_NO_AI": ""}), \
                patch.object(deals, "log") as log:
            deals.main(from_fetch=True)
            after_fetch = log.call_args.args[0]
            deals.main()
            alone = log.call_args.args[0]
        # 刚抓到真数据，下一步是看真数据，不能叫人去开示例页
        self.assertIn("python3 server.py 看刚抓到的项目", after_fetch)
        self.assertNotIn("--demo", after_fetch)
        self.assertIn("server.py --demo", alone)

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_page_explains_partial_and_first_visit(self):
        html = (fetch.HERE / "public/index.html").read_text(encoding="utf-8")
        js = JS_STUBS + "\n".join(js_function(html, n) for n in ("esc", "partialText", "emptyHTML", "dealEmptyHTML"))
        js += """
var S = {data: {items: []}};
const minLikes = () => 5;
const first = emptyHTML(0);
S.data.items = [{}];
console.log(JSON.stringify({first, category: emptyHTML(0), deals: dealEmptyHTML(false),
  limited: partialText(["V2EX", "GitHub API 限流"]),
  named: partialText(["V2EX", "x url:github.com lang:zh", "shortlink", "grok"]), bare: partialText([])}));
"""
        out = json.loads(subprocess.check_output(["node", "-e", js], text=True))
        self.assertIn("还没有抓到项目", out["first"])
        self.assertIn("这个分类还空着", out["category"])
        # 没填 AI 的人点刷新也抓不到优惠，空页要说清缺什么
        self.assertIn("AI 接口", out["deals"])
        # 手机宽度放不下的说明要能换行，不能截成省略号
        for text in ("决定 X 搜索只收哪种语言的推文", "目前只记开关状态，定时要自己设，见 README"):
            self.assertIn(f'<div class="cell-sub wrap-text">{text}</div>', html)
        self.assertIn("限流", out["limited"])
        self.assertIn("gh auth login", out["limited"])
        self.assertEqual(out["named"], "这轮没抓全：V2EX、X、Grok")
        self.assertEqual(out["bare"], "这轮没抓全")


if __name__ == "__main__":
    unittest.main(verbosity=2)
