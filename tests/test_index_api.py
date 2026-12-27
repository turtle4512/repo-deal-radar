#!/usr/bin/env python3
"""首屏精简索引 / 详情按需取 的 server 测试。

跑法：python3 tests/test_index_api.py
- 真起一个 ThreadingHTTPServer（端口 0），data.json / state.json 都指到临时目录，不碰正本。
- 不打网络：数据是现写的一份小 data.json。
"""
from __future__ import annotations

import gzip
import http.client
import json
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import server  # noqa: E402


def tweet(handle, likes, text="正文"):
    return {"id": "1" + likes, "url": f"https://x.com/{handle}/status/1{likes}", "handle": handle,
            "name": handle, "avatar": f"media/avatar-{handle}.jpg", "at": "2026-12-11T10:00:00Z",
            "likes": int(likes), "text": text}


def item(repo, likes, handles, **extra):
    return {
        "repo": repo, "url": "https://github.com/" + repo, "owner": repo.split("/")[0], "name": repo.split("/")[1],
        "stars": 10, "language": "Python", "gh_desc": "描述", "icon": None, "summary": "一句话",
        "points": ["要点一", "要点二"], "category": "开发", "latest_at": "2026-12-11T10:00:00Z",
        "pushed_at": "2026-12-10T10:00:00Z", "tweet_count": len(handles), "recommenders": handles,
        "tweets": [tweet(h, l) for h, l in zip(handles, likes)], **extra,
    }


class IndexApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        data_dir = root / "data"
        data_dir.mkdir()
        cls.old_paths = server.DATA, server.STATE, server.DATA_JSON
        server.DATA = data_dir
        server.STATE = data_dir / "state.json"
        cls.data_json = root / "data.json"
        server.DATA_JSON = cls.data_json
        cls.data = {"updated_at": "2026-12-11T11:00:00Z", "count": 2, "partial": True,
                    "partial_sources": ["grok"], "settings_snapshot": {},
                    "items": [item("a/one", ["3", "30"], ["u1", "u2"]),
                              item("b/two", ["5"], ["u3"], icon="media/av-b.png")]}
        cls.write_data()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.Handler, directory=str(server.PUBLIC)))
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.DATA, server.STATE, server.DATA_JSON = cls.old_paths
        cls.tmp.cleanup()

    # ------------------------------------------------------------ 工具
    @classmethod
    def write_data(cls):
        tmp = cls.data_json.with_suffix(".tmp")
        tmp.write_text(json.dumps(cls.data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cls.data_json)

    def get(self, path, headers=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        conn.request(method, path, headers=headers or {})
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res, body

    # ------------------------------------------------------------ 索引
    def test_build_index_shape(self):
        rows = server.build_index(self.data)
        self.assertEqual(len(rows), 2)
        one = rows[0]
        self.assertEqual(one[0], "a/one")
        self.assertEqual(one[7], ["u1", "u2"])      # 推文 handle 列表
        self.assertEqual(one[8], [3, 30])           # 对应的点赞
        self.assertEqual(one[9], "media/avatar-u1.jpg")   # 首个推荐人的头像
        # 不该带的：推文正文、要点、t.co 之类都不在索引里
        self.assertNotIn("正文", json.dumps(rows, ensure_ascii=False))
        self.assertNotIn("要点一", json.dumps(rows, ensure_ascii=False))

    def test_index_payload_meta(self):
        out = server.index_payload()
        self.assertEqual(out["v"], 1)
        self.assertEqual(out["updated_at"], "2026-12-11T11:00:00Z")
        self.assertTrue(out["partial"])
        self.assertEqual(out["partial_sources"], ["grok"])
        self.assertEqual(len(out["items"]), 2)

    def test_index_gzip_etag_and_304(self):
        res, raw = self.get("/api/index")
        self.assertEqual(res.status, 200)
        self.assertIsNone(res.getheader("Content-Encoding"))
        self.assertEqual(res.getheader("Cache-Control"), "no-cache")
        etag = res.getheader("ETag")
        self.assertTrue(etag)
        self.assertEqual(json.loads(raw)["count"], 2)

        res, packed = self.get("/api/index", {"Accept-Encoding": "gzip"})
        self.assertEqual(res.getheader("Content-Encoding"), "gzip")
        self.assertEqual(res.getheader("Vary"), "Accept-Encoding")
        self.assertEqual(res.getheader("ETag"), etag)
        self.assertEqual(gzip.decompress(packed), raw)

        res, body = self.get("/api/index", {"Accept-Encoding": "gzip", "If-None-Match": etag})
        self.assertEqual(res.status, 304)
        self.assertEqual(body, b"")
        self.assertEqual(res.getheader("Vary"), "Accept-Encoding")
        res, _ = self.get("/api/index", {"Accept-Encoding": "*;q=1, gzip;q=0"})
        self.assertIsNone(res.getheader("Content-Encoding"))
        self.assertEqual(res.getheader("Vary"), "Accept-Encoding")
        res, body = self.get("/api/index", {"If-None-Match": '"another", ' + etag.removeprefix("W/")})
        self.assertEqual((res.status, body), (304, b""))

    def test_points_for_search_are_separate_from_home_index(self):
        _, raw = self.get("/api/index")
        self.assertNotIn("要点一", raw.decode())
        self.assertNotIn("正文", raw.decode())
        res, body = self.get("/api/index/points")
        self.assertEqual(res.status, 200)
        self.assertEqual(json.loads(body)["a/one"], "要点一 要点二")
        res, body = self.get("/api/index/points", {"If-None-Match": res.getheader("ETag")})
        self.assertEqual((res.status, body), (304, b""))

    def test_repos_revalidates_after_favorite_post_on_same_connection(self):
        with self.subTest("HTTP/1.1 keep-alive"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            self.addCleanup(conn.close)
            conn.connect()
            sock = conn.sock

            def request(method, path, body=None, headers=None):
                conn.request(method, path, body=body, headers=headers or {})
                res = conn.getresponse()
                raw = res.read()
                self.assertEqual(res.version, 11)
                self.assertIs(conn.sock, sock)
                return res, raw

            path = "/api/repos?fav=want"
            res, raw = request("GET", path)
            self.assertEqual(json.loads(raw)["count"], 0)
            etag = res.getheader("ETag")
            self.assertTrue(etag)
            res, raw = request("GET", path, headers={"If-None-Match": etag})
            self.assertEqual((res.status, raw), (304, b""))

            body = json.dumps({"favorites": {"a/one": {"status": "want", "note": "测试"}}})
            try:
                res, raw = request("POST", "/api/state", body, {"Content-Type": "application/json"})
                self.assertEqual(res.status, 200)
                self.assertEqual(json.loads(raw)["favorites"]["a/one"]["note"], "测试")
                res, raw = request("GET", path, headers={"If-None-Match": etag})
                self.assertEqual(res.status, 200)
                self.assertNotEqual(res.getheader("ETag"), etag)
                self.assertEqual([row["repo"] for row in json.loads(raw)["items"]], ["a/one"])
            finally:
                request("POST", "/api/state", '{"favorites":{}}', {"Content-Type": "application/json"})

    def test_index_follows_data_json_swap(self):
        _, raw = self.get("/api/index")
        etag = self.get("/api/index")[0].getheader("ETag")
        extra = item("c/three", ["1"], ["u9"])
        try:
            # 抓完一轮：data.json 被原子替换 → 索引、ETag 都要跟着变
            self.data["items"].append(extra)
            self.write_data()
            res, raw2 = self.get("/api/index")
            self.assertNotEqual(res.getheader("ETag"), etag)
            self.assertEqual(len(json.loads(raw2)["items"]), 3)
            self.assertNotEqual(raw2, raw)
            # 带着旧 ETag 来：不再是 304，给新的
            res, _ = self.get("/api/index", {"If-None-Match": etag})
            self.assertEqual(res.status, 200)
        finally:             # 文件是几个用例共用的，换回去
            self.data["items"].remove(extra)
            self.write_data()

    def test_detail_has_tweets_points_and_304(self):
        res, raw = self.get("/api/repos/a/one")
        self.assertEqual(res.status, 200)
        self.assertEqual(res.getheader("Cache-Control"), "no-cache")
        out = json.loads(raw)
        self.assertEqual(out["points"], ["要点一", "要点二"])
        self.assertEqual(out["tweets"][1]["text"], "正文")
        self.assertEqual(out["favorite"], {"status": "", "note": ""})
        etag = res.getheader("ETag")
        res, body = self.get("/api/repos/a/one", {"If-None-Match": etag})
        self.assertEqual((res.status, body), (304, b""))
        # 找不到的照旧 200 + error（README 写明的口径，助手在用）
        res, raw = self.get("/api/repos/a/nope")
        self.assertEqual(res.status, 200)
        self.assertIn("error", json.loads(raw))

    def test_small_json_is_not_labelled_gzip(self):
        # 几十字节的响应不压；更不能「头说 gzip、正文没压」（浏览器直接报解码失败）
        res, body = self.get("/api/refresh", {"Accept-Encoding": "gzip, deflate, br, zstd"})
        self.assertIsNone(res.getheader("Content-Encoding"))
        self.assertIn("running", json.loads(body))

    def test_keep_alive_connection_survives_oversized_post(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        conn.request("POST", "/api/state", body=b"x" * 2_500_000,
                     headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        res.read()
        conn.request("GET", "/api/health")        # 同一条连接接着用：正文没读干净的话这里会乱
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        self.assertTrue(json.loads(res.read())["ok"])
        conn.close()


if __name__ == "__main__":
    unittest.main()
