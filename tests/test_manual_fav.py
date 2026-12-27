#!/usr/bin/env python3
"""手动收藏（打字 / 截图）的 server 测试。

跑法：python3 tests/test_manual_fav.py
- 真起一个 ThreadingHTTPServer（端口 0），GH_RADAR_DATA 指到临时目录，不碰正在跑的 8791 和 data/ 正本。
- GitHub 侧全部打桩（server.gh_api），所以断网也能跑。
"""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402


FAKE_REPOS = {
    "demo-owner-a/sample-drama": {
        "full_name": "demo-owner-a/sample-drama",
        "description": "示例工具",
        "stargazers_count": 1234,
        "language": "Python",
        "html_url": "https://github.com/demo-owner-a/sample-drama",
        "pushed_at": "2026-11-16T08:00:00Z",
        "owner": {"login": "demo-owner-a", "avatar_url": "https://avatars.githubusercontent.com/u/1?v=4"},
        "topics": ["demo"],
    },
    "demo-owner-b/sampleTV": {
        "full_name": "demo-owner-b/sampleTV",
        "description": "sampleTV 客户端",
        "stargazers_count": 42,
        "language": "TypeScript",
        "html_url": "https://github.com/demo-owner-b/sampleTV",
        "pushed_at": "2026-11-10T08:00:00Z",
        "owner": {"login": "demo-owner-b", "avatar_url": "https://avatars.githubusercontent.com/u/2?v=4"},
        "topics": [],
    },
}
SEARCH_ROWS = {"sampleTV": ["demo-owner-b/sampleTV"], "sample drama": ["demo-owner-a/sample-drama"]}


def fake_gh_api(path: str, timeout: int = 30):
    """把 gh api 的两种调用（repos/... 和 search/repositories?q=...）都打桩。"""
    if path.startswith("repos/"):
        full = path[len("repos/"):]
        hit = FAKE_REPOS.get(full) or FAKE_REPOS.get(
            next((k for k in FAKE_REPOS if k.lower() == full.lower()), ""), None)
        if not hit:
            raise server.GhError("HTTP 404: Not Found")
        return hit
    if path.startswith("search/repositories?q="):
        from urllib.parse import unquote
        q = unquote(path.split("q=", 1)[1].split("&", 1)[0])
        rows = []
        for key, names in SEARCH_ROWS.items():
            if key.lower() in q.lower():
                rows.extend(FAKE_REPOS[n] for n in names if n not in [r["full_name"] for r in rows])
        return {"total_count": len(rows), "items": rows}
    raise server.GhError("打桩没覆盖这个调用：" + path)


class ManualFavTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data_dir = Path(cls.tmp.name) / "data"
        cls.data_dir.mkdir()
        cls.old_paths = server.DATA, server.STATE, server.DATA_JSON
        cls.old_gh_api = staticmethod(server.gh_api)
        server.DATA = cls.data_dir
        server.STATE = cls.data_dir / "state.json"
        server.DATA_JSON = cls.data_dir / "data.json"
        server.DATA_JSON.write_text('{"items":[]}', encoding="utf-8")
        server.gh_api = fake_gh_api                 # 所有 GitHub 调用打桩
        server._meta_cache.clear()
        cls.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(server.Handler, directory=str(server.PUBLIC)))
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        if str(server.AUX_AI_DIR) not in sys.path:
            sys.path.insert(0, str(server.AUX_AI_DIR))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.DATA, server.STATE, server.DATA_JSON = cls.old_paths
        server.gh_api = cls.old_gh_api
        server._meta_cache.clear()
        cls.tmp.cleanup()

    # ------------------------------------------------------------ 工具
    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=20) as res:
            return json.loads(res.read().decode())

    def post(self, path, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return res.status, json.loads(res.read().decode())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode())

    # ------------------------------------------------------------ 解析
    def test_parse_repo_refs(self):
        refs = server.parse_repo_refs(
            "看这个 https://github.com/demo-owner-a/sample-drama 还有 demo-owner-b/sampleTV 和 a/b.git 和 abc/def")
        self.assertEqual(refs, [("demo-owner-a", "sample-drama"), ("demo-owner-b", "sampleTV"), ("abc", "def")])
        self.assertEqual(server.parse_repo_refs("小红书截图里的东西"), [])
        self.assertEqual(server.parse_repo_refs("sampleTV 这个项目"), [])

    # ------------------------------------------------------------ 打字
    def test_resolve_name_hits_github_search(self):
        code, out = self.post("/api/resolve", {"text": "sampleTV"})
        self.assertEqual(code, 200)
        repos = [c["repo"] for c in out["candidates"]]
        self.assertIn("demo-owner-b/sampleTV", repos)
        self.assertEqual(out["candidates"][0]["stars"], 42)
        self.assertEqual(out["candidates"][0]["language"], "TypeScript")

    def test_resolve_owner_repo_and_url_come_first(self):
        code, out = self.post("/api/resolve", {"text": "https://github.com/demo-owner-a/sample-drama"})
        self.assertEqual(code, 200)
        self.assertEqual(out["candidates"][0]["repo"], "demo-owner-a/sample-drama")
        self.assertEqual(out["candidates"][0]["summary"], "示例工具")

    def test_resolve_empty_is_400(self):
        code, out = self.post("/api/resolve", {"text": "   "})
        self.assertEqual(code, 400)
        self.assertIn("error", out)

    # ------------------------------------------------------------ 截图
    def test_resolve_image_uses_vision_chain(self):
        seen = {}

        def fake_ocr(data_url, timeout=150):
            seen["url"] = data_url
            return "推荐项目 sampleTV\n作者 demo-owner-b"

        orig = server.ocr_image
        server.ocr_image = fake_ocr
        try:
            # Near the supported image limit. The base64 JSON exceeds the ordinary POST limit.
            png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(server.MAX_IMAGE_BYTES - 8)).decode()
            code, out = self.post("/api/resolve", {"image": "data:image/png;base64," + png})
        finally:
            server.ocr_image = orig
        self.assertEqual(code, 200)
        self.assertTrue(seen["url"].startswith("data:image/png;base64,"))
        self.assertIn("sampleTV", out["ocr"])
        self.assertIn("demo-owner-b/sampleTV", [c["repo"] for c in out["candidates"]])

    def test_resolve_bad_image_is_400(self):
        code, out = self.post("/api/resolve", {"image": "data:image/tiff;base64,AAAA"})
        self.assertEqual(code, 400)
        self.assertIn("error", out)

    # ------------------------------------------------------------ 收藏
    def test_favorite_repo_lands_in_state_and_lists(self):
        code, out = self.post("/api/favorite-repo", {"repo": "demo-owner-a/sample-drama", "status": "want"})
        self.assertEqual(code, 200)
        state = out["state"]
        self.assertEqual(state["manual_repos"]["demo-owner-a/sample-drama"]["stars"], 1234)
        self.assertEqual(state["favorites"]["demo-owner-a/sample-drama"]["status"], "want")

        # 落盘了（重启也还在）
        on_disk = json.loads((self.data_dir / "state.json").read_text())
        self.assertIn("demo-owner-a/sample-drama", on_disk["manual_repos"])

        # /api/repos 里能看到，且带 fav 过滤能查出来
        listed = {it["repo"]: it for it in self.get("/api/repos")["items"]}
        self.assertIn("demo-owner-a/sample-drama", listed)
        self.assertTrue(listed["demo-owner-a/sample-drama"]["manual"])
        self.assertEqual(listed["demo-owner-a/sample-drama"]["stars"], 1234)
        only_want = [it["repo"] for it in self.get("/api/repos?fav=want")["items"]]
        self.assertIn("demo-owner-a/sample-drama", only_want)

        # 详情接口也能按仓库名查（不在推文数据里）
        detail = self.get("/api/repos/demo-owner-a/sample-drama")
        self.assertEqual(detail["repo"], "demo-owner-a/sample-drama")
        self.assertEqual(detail["favorite"]["status"], "want")

    def test_save_state_keeps_manual_repos_and_unfavorite_hides(self):
        self.post("/api/favorite-repo", {"repo": "demo-owner-a/sample-drama"})
        # 收藏页取消收藏：整块 favorites 替换
        code, out = self.post("/api/state", {"favorites": {}})
        self.assertEqual(code, 200)
        self.assertEqual(out["favorites"], {})
        self.assertIn("demo-owner-a/sample-drama", out["manual_repos"])   # 元数据留着
        listed = [it["repo"] for it in self.get("/api/repos")["items"]]
        self.assertNotIn("demo-owner-a/sample-drama", listed)              # 列表里不再出现

    def test_favorite_unknown_repo_is_502(self):
        code, out = self.post("/api/favorite-repo", {"repo": "nobody/nothing"})
        self.assertEqual(code, 502)
        self.assertIn("error", out)

    def test_favorite_bad_repo_shape_is_400(self):
        code, out = self.post("/api/favorite-repo", {"repo": "justaname"})
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
