#!/usr/bin/env python3
"""羊毛雷达测试：提取/合并/过期规则 + /api/deals + 优惠设置 + 前端分边静态断言。

跑法：python3 tests/test_deals.py
不联网：提取用离线样本，服务端把数据指到临时目录。
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import deal_logos as dl  # noqa: E402
import fetch_deals as fd  # noqa: E402
import server  # noqa: E402


HAS_MCP = importlib.util.find_spec("mcp") is not None      # 要 Python 3.10 以上，见 requirements.txt
HAS_PILLOW = importlib.util.find_spec("PIL") is not None


def doc(sid, text, links=(), at="2026-12-25T08:00:00Z", handle="tester", platform="x", **kw):
    got = fd.make_doc(sid, platform, f"https://x.com/{handle}/status/{sid.split(':')[-1]}", handle, at, text, links,
                      allow_no_link=True, **kw)
    assert got, sid
    return got


def row(sid, product, plan, offer, link=1, typ="优惠码", code="", claim="none", evidence="", **kw):
    return {"src": sid, "product": product, "plan": plan, "offer": offer, "type": typ, "code": code, "link": link,
            "link_role": "official", "who": "", "region": "", "deadline": "", "steps": [], "caveats": [],
            "claim": claim, "evidence": evidence, **kw}


class FakeAI:
    """假模型：整理时回事先写好的行；比对时按 same（产品+套餐 的集合）说哪些是同一个。"""

    def __init__(self, rows, same=(), confirm=True, broken=False, odd="\0"):
        self.rows, self.same, self.confirm, self.broken, self.odd = rows, set(same), confirm, broken, odd

    def __call__(self, prompt):
        if self.broken:
            return "抱歉，我帮不了"
        rules, _, rest = prompt.partition("\n\n" + fd.DATA_OPEN + "\n")
        items = json.loads(rest.rsplit(fd.DATA_CLOSE, 1)[0])
        if rules == fd.JUDGE_RULES:
            groups = {}
            for it in items:
                if (it["product"], it["plan"]) in self.same:
                    groups.setdefault((it["product"], it["plan"]), []).append(it["id"])
            return json.dumps({"groups": [g for g in groups.values() if len(g) > 1]})
        if rules == fd.CONFIRM_RULES:
            return json.dumps({"groups": [{"no": g["no"], "same": [i["id"] for i in g["items"] if self.odd not in i["offer"]]
                                           if self.confirm else []} for g in items]})
        ids = {d["id"] for d in items}
        return json.dumps([r for r in self.rows if r["src"] in ids], ensure_ascii=False)


CODE_URL = "https://chatgpt.com/pricing/offers?promoCode=EXAMPLECODE"


class DealExtractTest(unittest.TestCase):
    NOW = date(2026, 12, 25)

    def run_round(self, docs, ai, prev=None, state=None, settings=None, stamp="2026-12-25T09:00:00Z"):
        self.state = state or {"v": fd.CLUSTER_VERSION, "clusters": {}, "created": {}, "last": {}, "aliases": {},
                               "alias_at": {}}
        return fd.organize(docs, prev or {}, self.NOW, settings=settings, ai=ai, state=self.state, cache={}, stamp=stamp)

    def test_same_code_merges_and_counts_people_once(self):
        docs = [doc("x:1", "优惠码 EXAMPLECODE 首月免费，我刚刚已经领到了", [CODE_URL + "&utm_source=x"], handle="a"),
                doc("x:2", "ChatGPT Business 优惠码 EXAMPLECODE 一席位 0 元", [CODE_URL], handle="b"),
                doc("x:3", "再发一次 ChatGPT 优惠码 EXAMPLECODE", [CODE_URL], handle="a")]
        docs[0]["text"] = "ChatGPT " + docs[0]["text"]
        rows = [row("x:1", "ChatGPT", "Team", "首月免费 1 个席位", code="EXAMPLECODE", claim="received", evidence="我刚刚已经领到了",
                    steps=["打开链接", "选 1 个席位"]),
                row("x:2", "ChatGPT", "Business", "首月 1 个席位 0 元", code="EXAMPLECODE",
                    steps=["打开优惠链接", "选席位", "付 0 元"]),
                row("x:3", "ChatGPT", "", "Business 首月免费一席位", code="EXAMPLECODE")]
        items, _ = self.run_round(docs, FakeAI(rows))
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual((it["product"], it["plan"], it["code"]), ("ChatGPT", "Business", "EXAMPLECODE"))
        self.assertEqual((it["recommender_count"], it["tweet_count"]), (2, 3))  # 同一个人发两条只算 1 人
        self.assertEqual((it["status"], it["link_kind"], it["claim_url"]), ("working", "official", CODE_URL))
        self.assertIn(it["steps"], (["打开链接", "选 1 个席位"], ["打开优惠链接", "选席位", "付 0 元"]))  # 不把两个人的接起来

    def test_different_offers_never_merge(self):
        url = "https://openai.com/chatgpt/pricing"
        docs = [doc(f"x:{n}", f"ChatGPT {p} 优惠 免费", [url], handle=f"u{n}")
                for n, p in enumerate(("Plus 首月", "Pro 首月", "Business 1 席位", "Business 5 席位"))]
        rows = [row("x:0", "ChatGPT", "Plus", "Plus 首月免费试用"), row("x:1", "ChatGPT", "Pro", "Pro 首月 20 美元"),
                row("x:2", "ChatGPT", "Business", "首月免费 1 个席位"), row("x:3", "ChatGPT", "Business", "首月免费 5 个席位")]
        # 模型第一遍说 Business 那两条一样，第二遍核对否了 → 不并
        items, info = self.run_round(docs, FakeAI(rows, same={("ChatGPT", "Business")}, confirm=False))
        self.assertEqual(len(items), 4)
        # 两条优惠码不同，模型两遍都说一样也不并
        a, b = row("x:2", "ChatGPT", "Business", "首月免费"), row("x:3", "ChatGPT", "Business", "首月免费")
        self.assertFalse(fd.ai_may_merge({**a, "base": "ChatGPT", "code": "AAAA1111"}, {**b, "base": "ChatGPT", "code": "BBBB2222"}))
        self.assertFalse(fd.ai_may_merge({"base": "ChatGPT", "plan": "Plus"}, {"base": "ChatGPT", "plan": "Pro"}))

    def test_same_offer_different_words_merges_when_both_passes_agree(self):
        docs = [doc("x:1", "Claude Pro 免费试用 7 天", ["https://claude.ai/upgrade"], handle="a"),
                doc("x:2", "Claude Pro free trial 一周", ["https://claude.com/pricing"], handle="b")]
        rows = [row("x:1", "Claude", "Pro", "Pro 免费试用 7 天", typ="免费试用"),
                row("x:2", "Claude", "Pro", "Pro 可以免费用一周", typ="免费试用")]
        items, info = self.run_round(docs, FakeAI(rows, same={("Claude", "Pro")}))
        self.assertEqual((len(items), items[0]["recommender_count"], info["merge"]["by_ai"]), (1, 2, 1))

    def test_one_odd_item_does_not_sink_the_group(self):
        docs = [doc(f"x:{n}", f"Claude Pro 免费试用 {t}", [u], handle=f"u{n}") for n, (t, u) in enumerate((
            ("7 天", "https://claude.ai/upgrade"), ("一周", "https://claude.com/pricing"), ("30 天", "https://claude.ai/")))]
        rows = [row("x:0", "Claude", "Pro", "免费试用 7 天"), row("x:1", "Claude", "Pro", "Pro 可以免费用一周"),
                row("x:2", "Claude", "Pro", "免费试用 30 天")]
        items, _ = self.run_round(docs, FakeAI(rows, same={("Claude", "Pro")}, odd="30 天"))
        self.assertEqual(sorted(i["recommender_count"] for i in items), [1, 2])

    def test_wrong_link_fake_site_and_unknown_product_dropped(self):
        docs = [doc("x:1", "Google Cloud 送 300 美元赠金优惠", ["https://openai.com/chatgpt/pricing"]),
                doc("x:2", "ChatGPT 免费一个月", ["https://chatgpt-free-offer.top/claim"]),
                doc("x:3", "Grok 免费额度", ["https://model-toolkit.apps.grok.bot/"]),
                doc("x:4", "Claude 免费额度", ["https://claude.ai/upgrade"])]
        rows = [row("x:1", "Google Cloud", "", "新用户送 300 美元赠金", typ="云赠金"),
                row("x:2", "ChatGPT", "", "免费用一个月", typ="免费试用"),
                row("x:3", "Grok", "", "每天送免费额度", typ="免费额度"),
                row("x:4", "Kiro", "", "原文里没提过的产品", typ="免费额度")]
        items, info = self.run_round(docs, FakeAI(rows))
        self.assertEqual(items, [])
        self.assertEqual(info["dropped"], {"link": 3, "product": 1})

    def test_other_brand_homepage_is_wrong_link(self):
        text = "合集：Gemini 免费用，DeepSeek 也免费；用 ChatGPT 订阅可领 Devin 额度"
        self.assertTrue(fd.link_conflict("Gemini", "https://chat.deepseek.com/", text))
        shifted = "Cerebras 推理快；硅基流动 国内模型多；Ollama 本地跑；Groq 速度快"
        self.assertTrue(fd.link_conflict("Cerebras", "https://cloud.siliconflow.cn/", shifted))
        self.assertTrue(fd.link_conflict("硅基流动", "https://ollama.com/", shifted))
        self.assertTrue(fd.link_conflict("Groq", "https://cloud.cerebras.ai/", shifted))
        self.assertFalse(fd.link_conflict("ChatGPT", "https://app.devin.ai/chatgpt", text))
        self.assertFalse(fd.link_conflict("Gemini", "https://gemini.google/subscriptions/", text))

    def test_plan_note_in_brackets_is_not_a_tier(self):
        self.assertFalse(fd.plan_conflict("Pro (5TB)", "Pro（美区 iPhone 定向档）"))
        self.assertTrue(fd.plan_conflict("Business（1 席位）", "Business（5 席位）"))
        self.assertTrue(fd.plan_conflict("Pro (5TB)", "Ultra (5TB)"))
        self.assertTrue(fd.plan_conflict("Pro（国际站）", "专业版（CN 月付）"))

    def test_vague_row_does_not_chain_two_deals(self):
        deals = [{"offer": "Max 每月送 $100"}, {"offer": "订阅用户每月送 API 额度"}, {"offer": "Ultra 每月送 200 美元"}]
        dsu = fd._Dsu(3)
        self.assertTrue(fd.clusters_compatible(deals, dsu, 0, 1))
        dsu.union(0, 1)
        self.assertFalse(fd.clusters_compatible(deals, dsu, 1, 2))
        self.assertEqual(fd.money_of("最高 35 万美元"), fd.money_of("up to $350,000"))

    def test_login_redirect_unwrapped(self):
        self.assertEqual(fd.clean_url("https://chatgpt.com/auth/login?next=%2F%3Fpromo_campaign%3Dplus-1-month-free"),
                         "https://chatgpt.com/?promo_campaign=plus-1-month-free")
        self.assertEqual(fd.clean_url("https://accounts.google.com/v3/signin/identifier?continue=https%3A%2F%2Fone.google.com%2Foffer"),
                         "https://one.google.com/offer")
        bad = "https://accounts.google.com/v3/signin/identifier?continue=https%3A%2F%2Fevil.example%2F"
        self.assertNotIn("evil.example/", fd.clean_url(bad).split("?")[0])

    def test_bad_ai_answer_or_no_ai_writes_nothing(self):
        docs = [doc("x:1", "ChatGPT Plus 首月免费，优惠码 ABCD1234", ["https://chatgpt.com/pricing"])]
        self.assertEqual(self.run_round(docs, FakeAI([], broken=True))[0], [])
        self.assertEqual(self.run_round(docs, False)[0], [])

    def test_expired_and_dead(self):
        docs = [doc("x:1", "Claude 学生免费额度", ["https://claude.ai/student-offer"]),
                doc("x:2", "Cursor 免费试用", ["https://cursor.com/pricing"]),
                doc("x:3", "Kiro 免费额度 已经领不到了", ["https://kiro.dev/pricing"])]
        rows = [row("x:1", "Claude", "", "学生免费额度", typ="学生/开源福利", deadline="2026-12-24"),
                row("x:2", "Cursor", "", "免费试用两周", typ="免费试用", deadline="2026-12-01"),
                row("x:3", "Kiro", "", "注册就送免费额度", typ="免费额度", claim="failed", evidence="已经领不到了")]
        got = {it["product"]: it["status"] for it in self.run_round(docs, FakeAI(rows))[0]}
        self.assertEqual(got, {"Claude": "expired", "Kiro": "dead"})  # 过期 14 天以上的删掉

    def test_disabled_product_not_admitted(self):
        docs = [doc("x:1", "Claude 免费试用一个月", ["https://claude.ai/upgrade"])]
        ai = FakeAI([row("x:1", "Claude", "", "免费试用一个月", typ="免费试用")])
        self.assertEqual(len(self.run_round(docs, ai)[0]), 1)
        self.assertEqual(self.run_round(docs, ai, settings={"products": {"Claude": False}})[0], [])

    def test_ids_survive_merge_and_live_id_never_aliased(self):
        docs = [doc("x:1", "Claude Pro 免费试用 7 天", ["https://claude.ai/upgrade"], handle="a"),
                doc("x:2", "Claude Pro free trial 一周", ["https://claude.com/pricing"], handle="b")]
        rows = [row("x:1", "Claude", "Pro", "Pro 免费试用 7 天", typ="免费试用"),
                row("x:2", "Claude", "Pro", "Pro 可以免费用一周", typ="免费试用")]
        apart, _ = self.run_round(docs, FakeAI(rows))
        old = {it["id"] for it in apart}
        self.assertEqual(len(old), 2)
        merged, info = self.run_round(docs, FakeAI(rows, same={("Claude", "Pro")}), state=self.state)
        self.assertEqual(len(merged), 1)
        now = merged[0]["id"]
        self.assertIn(now, old)
        self.assertEqual(info["aliases"], {(old - {now}).pop(): now})

    def test_legacy_id_kept_for_same_code(self):
        prev = {"items": [{"id": "old1", "code": "EXAMPLECODE", "product": "ChatGPT Business", "type": "优惠码"}]}
        docs = [doc("x:1", "ChatGPT 优惠码 EXAMPLECODE", [CODE_URL]),
                doc("x:2", "ChatGPT Business 五个席位 优惠", ["https://chatgpt.com/pricing"], handle="b"),
                doc("x:3", "ChatGPT Business 五个席位 优惠", ["https://chatgpt.com/pricing"], handle="c")]
        rows = [row("x:1", "ChatGPT", "Business", "首月 1 席位 0 元", code="EXAMPLECODE"),
                row("x:2", "ChatGPT", "Business", "五个席位首月免费"), row("x:3", "ChatGPT", "Business", "五个席位首月免费")]
        items, info = self.run_round(docs, FakeAI(rows, same={("ChatGPT", "Business")}, confirm=False), prev=prev)
        live = {it["id"] for it in items}
        self.assertFalse(live & set(info["aliases"]))


class DealsApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.data_dir = root / "data"
        cls.data_dir.mkdir()
        cls.old = (server.DATA, server.STATE, server.DATA_JSON, server.DEALS_JSON, server.lookup_user)
        server.DATA = cls.data_dir
        server.STATE = cls.data_dir / "state.json"
        server.DATA_JSON = root / "data.json"
        server.DEALS_JSON = root / "deals.json"
        server.DATA_JSON.write_text(json.dumps({"updated_at": "2026-12-25T00:00:00Z", "items": []}), encoding="utf-8")
        cls.deals = {
            "updated_at": "2026-12-25T09:00:00Z", "partial": False, "partial_sources": [], "count": 2,
            "items": [
                {"id": "d1", "key": "code:EXAMPLECODE", "product": "ChatGPT Business",
                 "plan": "Business",
                 "offer": "ChatGPT Business 首月 1 席位 0 元", "code": "EXAMPLECODE",
                 "claim_url": "https://chatgpt.com/pricing/offers?promoCode=EXAMPLECODE",
                 "link_kind": "official", "type": "优惠码", "status": "working",
                 "status_label": "有人领到", "who": "受邀账号", "region": "美区卡",
                 "steps": ["打开优惠链接", "确认应付 0 元"], "caveats": ["次月自动续费"],
                 "latest_at": "2026-12-25T08:00:00Z", "expires_at": "", "deadline": "",
                 "recommender_count": 3, "tweet_count": 3,
                 "recommenders": [{"handle": "alice", "name": "Alice", "platform": "x", "count": 1}],
                 "sources": [{"id": "s1", "handle": "alice", "name": "Alice",
                              "avatar": "https://pbs.twimg.com/profile_images/1/a.jpg",
                              "text": "实测首月0元成功原话", "likes": 12,
                              "at": "2026-12-25T08:00:00Z", "platform": "x",
                              "url": "https://x.com/alice/status/1", "claim": "received"}]},
                {"id": "d2", "key": "campaign:team-1-month-free", "product": "ChatGPT Business",
                 "offer": "ChatGPT Business 首月免费（最多 5 个席位，0 元）", "code": "",
                 "claim_url": "https://chatgpt.com/?promo_campaign=team-1-month-free",
                 "link_kind": "official", "type": "免费试用", "status": "expired",
                 "latest_at": "2026-12-14T08:00:00Z", "expires_at": "2026-12-01",
                 "expired_at": "2026-12-01", "sources": [], "tweet_count": 1},
            ],
        }
        server.DEALS_JSON.write_text(json.dumps(cls.deals, ensure_ascii=False), encoding="utf-8")
        def fake_lookup(handle):
            return {"handle": handle.lstrip("@"), "name": "测试博主", "avatar": ""}
        server.lookup_user = fake_lookup
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.Handler, directory=str(server.PUBLIC)))
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.DATA, server.STATE, server.DATA_JSON, server.DEALS_JSON, server.lookup_user = cls.old
        server._deals_cache.update(key=None, data=None, index=None, index_raw=None, index_gz=None, etag=None)
        server._data_cache.update(key=None, data=None)
        cls.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=raw, headers=hdrs)
        res = conn.getresponse()
        data = res.read()
        status, etag = res.status, res.getheader("ETag")
        conn.close()
        return status, json.loads(data) if data and data[:1] in b"{[" else data, etag

    def test_deals_api_filters_and_revalidate(self):
        status, out, etag = self.req("GET", "/api/deals")
        self.assertEqual(status, 200)
        self.assertEqual(out["count"], 2)
        self.assertEqual([it["id"] for it in out["items"]], ["d1", "d2"])  # 过期沉底
        status, body, _ = self.req("GET", "/api/deals", headers={"If-None-Match": etag})
        self.assertEqual((status, body), (304, b""))
        _, out, _ = self.req("GET", "/api/deals?q=EXAMPLECODE")
        self.assertEqual([it["id"] for it in out["items"]], ["d1"])
        _, out, _ = self.req("GET", "/api/deals?type=" + __import__("urllib.parse").parse.quote("免费试用"))
        self.assertEqual([it["id"] for it in out["items"]], ["d2"])
        _, out, _ = self.req("GET", "/api/deals?product=" + __import__("urllib.parse").parse.quote("ChatGPT Business"))
        self.assertEqual(out["count"], 2)

    def test_state_holds_separate_deal_favorites_and_settings(self):
        status, state, _ = self.req("POST", "/api/state", {
            "favorites": {"deal:d1": {"status": "want", "note": "要先试这个"}, "a/one": {"status": "tried"}},
            "settings": {"deals": {"show_expired": False, "products": {"Claude": False},
                                   "bloggers": [{"handle": "@dealwatcher", "enabled": True, "name": "W"}]}},
        })
        self.assertEqual(status, 200)
        self.assertEqual(state["favorites"]["deal:d1"]["status"], "want")
        self.assertEqual(state["settings"]["deals"]["show_expired"], False)
        self.assertEqual(state["settings"]["deals"]["products"], {"Claude": False})
        self.assertEqual(state["settings"]["deals"]["bloggers"][0]["handle"], "dealwatcher")
        # GitHub 的收藏不受影响，键不撞
        self.assertEqual(state["favorites"]["a/one"]["status"], "tried")
        _, out, _ = self.req("GET", "/api/deals?fav=want")
        self.assertEqual([it["id"] for it in out["items"]], ["d1"])
        _, out, _ = self.req("GET", "/api/deals?fav=tried")
        self.assertEqual(out["items"], [])

    def test_favorite_follows_merged_deal(self):
        self.req("POST", "/api/state", {"favorites": {"deal:gone": {"status": "tried", "note": "记着", "at": "2026-12-20T00:00:00Z"}}})
        server.DEALS_JSON.write_text(json.dumps({**self.deals, "id_aliases": {"gone": "d1"}}), encoding="utf-8")
        try:
            faves = self.req("GET", "/api/state")[1]["favorites"]
            self.assertEqual((list(faves), faves["deal:d1"]["note"]), (["deal:d1"], "记着"))
            self.assertEqual([i["id"] for i in self.req("GET", "/api/deals?fav=tried")[1]["items"]], ["d1"])
        finally:
            server.DEALS_JSON.write_text(json.dumps(self.deals, ensure_ascii=False), encoding="utf-8")

    @unittest.skipUnless(HAS_MCP, "没装 mcp")
    def test_mcp_tools_against_server(self):
        import asyncio
        import os
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        server.DATA_JSON.write_text(json.dumps({"updated_at": "2026-12-25T00:00:00Z", "items": [
            {"repo": "cli/cli", "stars": 5, "summary": "命令行", "points": ["好用"], "recommenders": ["a"],
             "tweets": [{"handle": "a", "text": "推荐", "likes": 3}], "latest_at": "2026-12-25T00:00:00Z"}]}), encoding="utf-8")
        self.req("POST", "/api/state", {"favorites": {}})
        params = StdioServerParameters(command=sys.executable, args=[str(HERE / "radar_mcp.py")],
                                       env={**os.environ, "RADAR_URL": f"http://127.0.0.1:{self.port}"})

        async def go():
            async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
                await s.initialize()

                async def call(name, **args):
                    res = await s.call_tool(name, args)
                    self.assertFalse(res.isError, res.content)
                    return json.loads(res.content[0].text)

                self.assertEqual(len((await s.list_tools()).tools), 6)
                self.assertEqual((await call("search_github_projects", query="命令"))["items"][0]["repo"], "cli/cli")
                self.assertEqual((await call("get_github_project", repo="cli/cli"))["tweets"][0]["text"], "推荐")
                self.assertEqual([i["id"] for i in (await call("search_deals", product="chatgpt"))["items"]], ["d1"])
                self.assertEqual((await call("search_deals", include_expired=True, limit=1))["total"], 2)
                self.assertIn("error", await call("set_favorite", kind="deal", id="nope"))
                await call("set_favorite", kind="github", id="cli/cli", status="已试过")
                await call("set_favorite", kind="deal", id="d1", note="先试")
                await call("set_favorite", kind="deal", id="d1", status="已试过")
                self.assertEqual((await call("get_deal", deal_id="d1"))["favorite"]["note"], "先试")
                favs = (await call("list_favorites"))["items"]
                self.assertEqual({(f["kind"], f["id"], f["status"]) for f in favs},
                                 {("github", "cli/cli", "已试过"), ("deal", "d1", "已试过")})
                self.assertEqual((await call("list_favorites", kind="deal", status="想试"))["total"], 0)

        asyncio.run(go())

    def test_deal_blogger_endpoint_keeps_gh_bloggers(self):
        self.req("POST", "/api/state", {"settings": {"bloggers": [{"handle": "ghwatch", "enabled": True}]}})
        status, state, _ = self.req("POST", "/api/deal-blogger", {"handle": "@dealwatch2"})
        self.assertEqual(status, 200)
        self.assertEqual([b["handle"] for b in state["settings"]["deals"]["bloggers"]], ["dealwatch2"])
        self.assertEqual([b["handle"] for b in state["settings"]["bloggers"]], ["ghwatch"])

    def test_deals_index_slim_gzip_etag_and_detail_endpoint(self):
        import gzip
        status, idx, etag = self.req("GET", "/api/deals/index")
        self.assertEqual(status, 200)
        self.assertTrue(etag)
        self.assertEqual(idx["v"], 1)
        self.assertEqual(len(idx["items"]), 2)
        row0 = idx["items"][0]
        self.assertEqual((row0[0], row0[1], row0[4], row0[6], row0[7], row0[12]),
                         ("d1", "ChatGPT Business", "EXAMPLECODE", "official", "working", 3))
        self.assertEqual(row0[14], ["https://pbs.twimg.com/profile_images/1/a.jpg"])
        self.assertEqual(row0[15], "@alice")
        # 精简索引不含详情里的步骤、坑和推文原话
        raw_txt = json.dumps(idx, ensure_ascii=False)
        self.assertNotIn("打开优惠链接", raw_txt)
        self.assertNotIn("次月自动续费", raw_txt)
        self.assertNotIn("实测首月0元成功原话", raw_txt)
        # 304 复验 + gzip 压缩
        status, body, _ = self.req("GET", "/api/deals/index", headers={"If-None-Match": etag})
        self.assertEqual((status, body), (304, b""))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        conn.request("GET", "/api/deals/index", headers={"Accept-Encoding": "gzip"})
        res = conn.getresponse()
        packed = res.read()
        conn.close()
        if res.getheader("Content-Encoding") == "gzip":
            self.assertEqual(json.loads(gzip.decompress(packed)), idx)
        # 单条详情：完整返回 who/region/steps/caveats/sources/favorite，并支持 304 与未知编号
        self.req("POST", "/api/state", {"favorites": {"deal:d1": {"status": "want", "note": "详情备注"}}})
        status, detail, detag = self.req("GET", "/api/deals/d1")
        self.assertEqual(status, 200)
        self.assertEqual((detail["who"], detail["region"]), ("受邀账号", "美区卡"))
        self.assertEqual(detail["steps"], ["打开优惠链接", "确认应付 0 元"])
        self.assertEqual(detail["caveats"], ["次月自动续费"])
        self.assertEqual(detail["sources"][0]["text"], "实测首月0元成功原话")
        self.assertEqual(detail["favorite"]["note"], "详情备注")
        status, body, _ = self.req("GET", "/api/deals/d1", headers={"If-None-Match": detag})
        self.assertEqual((status, body), (304, b""))
        status, missing, _ = self.req("GET", "/api/deals/nope999")
        self.assertEqual(status, 200)
        self.assertIn("error", missing)

    def test_deal_detail_follows_alias_and_deals_sort_recommenders(self):
        extra = {
            **self.deals,
            "id_aliases": {"old-d1": "d1"},
            "items": [
                self.deals["items"][0],
                {"id": "d3", "product": "Claude", "offer": "假日双倍额度", "code": "",
                 "claim_url": "https://support.claude.com/holiday", "link_kind": "official",
                 "type": "额度活动", "status": "official", "latest_at": "2026-12-24T08:00:00Z",
                 "deadline": "2026-12-28", "expires_at": "2026-12-28",
                 "recommender_count": 14, "tweet_count": 20, "sources": []},
                self.deals["items"][1],
            ],
        }
        server.DEALS_JSON.write_text(json.dumps(extra, ensure_ascii=False), encoding="utf-8")
        try:
            _, aliased, _ = self.req("GET", "/api/deals/old-d1")
            self.assertEqual(aliased["id"], "d1")
            _, by_rec, _ = self.req("GET", "/api/deals?sort=recommenders")
            self.assertEqual([i["id"] for i in by_rec["items"]], ["d3", "d1", "d2"])  # 14人 > 3人，过期沉底
            _, by_dl, _ = self.req("GET", "/api/deals?sort=deadline")
            self.assertEqual([i["id"] for i in by_dl["items"]], ["d3", "d1", "d2"])  # 有截止日的在前，过期沉底
        finally:
            server.DEALS_JSON.write_text(json.dumps(self.deals, ensure_ascii=False), encoding="utf-8")


class FrontendStaticTest(unittest.TestCase):
    def test_index_has_deals_routes_tabbar_and_escaping(self):
        html = (HERE / "public" / "index.html").read_text(encoding="utf-8")
        for needle in ('#/deals', '#/deals/d/', 'switch-mode', 'pathFor(S.mode', 'function renderDealsHome',
                       'function renderDealsSearch', 'function renderDealsFavorites',
                       'function renderDealsSettings', 'function dealDetailHTML', 'function openDealDetail',
                       'function isLimitedDeal', 'deal:" + dealId', 'openThirdPartySheet',
                       'esc(it.offer', 'esc(code)', 'safeUrl(it.claim_url)',
                       '{id:"recommenders", label:"推荐人数最多"}',
                       '{id:"limited", label:"限时优惠"}', '{id:"evergreen", label:"长期免费"}',
                       'api/deals/index', '/api/deals/'):
            self.assertIn(needle, html)
        # 修复「全部产品」选中时深底黑字：.subpills .pill.on 必须覆盖 .subpills .pill 背景
        self.assertIn('.subpills .pill.on{background:var(--green);color:#0b1a12', html)
        # 列表行使用分段加载 paintFeed(..., dealRowHTML)
        self.assertIn('paintFeed(groups, anim, target || Math.max(FEED_FIRST, feedShown, feedMin), dealRowHTML)', html)


# 从页面里抠出真函数交给 node 跑；不相干的依赖用空壳顶上
JS_STUBS = """
const ICON = new Proxy({}, {get: () => ""});
const dealId = it => it.id, dealExpired = () => false, dealRecCount = () => 3, dealFavKey = it => "deal:" + it.id;
const dealDeadlineShort = () => ({text: "长期", cls: ""}), dealDeadlineText = () => "长期", dealPlanLabel = () => "";
const dealAvatarsOf = () => ({avatars: [], first: "@someone", initial: "S"});
const dealTileHTML = () => "", dealBadgesHTML = () => "", relTime = () => "3 天前";
const rankDealSources = x => x, dealSourceHTML = () => "", favZoneHTML = () => "";
const favOf = () => ({status: "want", note: ""});
"""


def js_function(html, name):
    if name == "esc":   # esc 是箭头函数
        start = html.index("const esc = ")
        return html[start:html.index(";\n\n", start) + 3]
    start = html.find(f"function {name}(")
    if start < 0:   # 页面里没有这个函数就不带，让断言自己说话
        return ""
    if html[:start].endswith("async "):
        start -= len("async ")
    return html[start:html.index("\n}\n", start) + 3]


@unittest.skipUnless(shutil.which("node"), "没装 node")
class FrontendDealsRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (HERE / "public" / "index.html").read_text(encoding="utf-8")

    def run_js(self, names, body):
        src = JS_STUBS + "\n".join(js_function(self.html, n) for n in names) + body
        got = subprocess.run(["node", "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(got.returncode, 0, got.stderr)
        return json.loads(got.stdout)

    def test_list_row_has_only_wanted_fields(self):
        row_html = self.run_js(["esc", "rowFavHTML", "dealRowHTML"], """
console.log(JSON.stringify(dealRowHTML({id: "a", product: "P", offer: "O", code: "ABC", latest_at: "2026-12-01"}, 0)));
""")
        self.assertNotIn("@someone", row_html)
        self.assertNotIn("3 天前", row_html)
        meta, rec = row_html.split('class="row-rec deal-rec"')
        self.assertNotIn("row-fav", meta)      # 收藏标记不跟码、截止日挤一行
        self.assertIn("想试", rec)

    def test_third_party_risk_prefix_not_repeated(self):
        detail = self.run_js(["esc", "safeUrl", "dealRiskText", "dealDetailHTML"], """
console.log(JSON.stringify(dealDetailHTML({id: "a", link_kind: "third_party",
  url_risk: "第三方链接（非官方域名）；匿名运营"})));
""")
        self.assertIn("第三方链接（非官方域名）：匿名运营", detail)
        self.assertEqual(detail.count("第三方链接（非官方域名）"), 1)

    def test_detail_never_stays_loading_when_fetch_fails(self):
        out = self.run_js(["esc", "safeUrl", "dealRiskText", "dealDetailEmptyHTML", "dealDetailHTML",
                           "fillDealDetail"], """
const dState = "open", S = {currentKind: "deal"}, bindDetail = () => {};
const dpanel = {innerHTML: "", querySelector: () => null};
let reply;
const api = async () => reply();
(async () => {
  const out = [];
  for (const [r, extra] of [
      [() => ({error: "没找到"}), {product: "加载中…", _placeholder: true}],
      [() => { throw new Error("HTTP 500"); }, {product: "加载中…", _placeholder: true}],
      [() => { throw new Error("HTTP 500"); }, {product: "ChatGPT"}]]){
    reply = r;
    S.current = Object.assign({id: "a", slim: true}, extra);
    dpanel.innerHTML = dealDetailHTML(S.current);   // 打开详情时先画的那一版
    await fillDealDetail(S.current, "a");
    out.push(dpanel.innerHTML);
  }
  console.log(JSON.stringify(out));
})();
""")
        gone, failed_new, failed_known = out
        self.assertIn("这条优惠已经不在了", gone)
        self.assertIn("详情没加载出来", failed_new)
        self.assertIn("ChatGPT", failed_known)
        self.assertIn("领取链接没加载出来", failed_known)
        for page in out:
            self.assertNotIn("加载中", page)
            self.assertNotIn("正在加载", page)

    def test_row_styles_keep_text_readable(self):
        for needle in (".deal-meta{flex-wrap:wrap;",                              # 码放不下就换行，不截
                       "text-overflow:ellipsis;flex:1 1 0;min-width:2.6em}",       # 套餐名先让位给产品名
                       ".cell-sub.wrap-text{white-space:normal}", 'class="cell-sub wrap-text">关掉后',
                       ".deal-row:active:has(.deal-code-pill:active){opacity:1;transform:none}"):
            self.assertIn(needle, self.html)


@unittest.skipUnless(HAS_PILLOW, "没装 Pillow")
class LogoTest(unittest.TestCase):
    """产品 logo：认自己的官网、不拿汇总站和别人家的图标，拿不到就退回首字母。"""

    @staticmethod
    def png(color, size=64, alpha=255):
        import io
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGBA", (size, size), color + (alpha,)).save(out, "PNG")
        return out.getvalue()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = dl.fetch.MEDIA
        dl.fetch.MEDIA = Path(self.tmp.name)
        self.addCleanup(setattr, dl.fetch, "MEDIA", old)

    def test_site_host_only_own_site(self):
        self.assertEqual(dl.site_host("Synthesia", [("https://aifree.dev/x", "third_party"),
                                                    ("https://www.synthesia.io/a", "third_party")]), "synthesia.io")
        self.assertEqual(dl.site_host("Lovart", [("https://stripe.com/x", "third_party")]), "")
        self.assertEqual(dl.site_host("某产品", [("https://mp.weixin.qq.com/s/1", "official")]), "")
        self.assertEqual(dl.site_host("Otter.ai", []), "otter.ai")

    def test_brand_needs_no_network(self):
        def boom(url):
            raise AssertionError("不该联网")
        got = dl.logo_for("Claude", [], {}, get=boom)
        self.assertTrue((Path(self.tmp.name) / got.removeprefix("media/")).exists())

    def test_every_brand_has_a_file(self):
        self.assertEqual([b for b in set(dl.BRANDS.values()) if not (dl.BRAND_DIR / f"{b}.png").exists()], [])

    def test_miss_is_remembered_and_small_icon_dropped(self):
        calls, miss = [], {}
        links = [("https://foobar.ai/", "official")]

        def tiny(url):
            calls.append(url)
            return self.png((255, 0, 0), 16)
        self.assertEqual(dl.logo_for("Foobar", links, miss, get=tiny), "")
        self.assertEqual(dl.logo_for("Foobar", links, miss, get=tiny), "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(dl.logo_for("Foobar", links, {}, get=lambda u: self.png((255, 0, 0))),
                         "media/logo-site-foobar.ai.png")

    @unittest.skipUnless(shutil.which("node"), "没装 node")
    def test_index_carries_logo_and_page_only_takes_local_file(self):
        rows = server.build_deals_index({"items": [{"id": "a", "product": "Claude", "logo": "media/logo-x.png"}]})
        self.assertEqual(rows[0][17], "media/logo-x.png")
        page = (HERE / "public" / "index.html").read_text(encoding="utf-8")
        fn = page[page.index("function dealLogoHTML"):page.index("function dealItems")]
        js = "const esc=s=>String(s);" + fn + """
          console.log(JSON.stringify(["media/logo-x.png","https://e.com/a.png",'media/logo-x.png" onload="1',""]
            .map(l => dealLogoHTML({logo:l}).length > 0)))"""
        got = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(got), [True, False, False, False])


class PillRowTest(unittest.TestCase):
    def test_pill_rows_only_scroll_sideways(self):
        page = (HERE / "public" / "index.html").read_text(encoding="utf-8")
        rule = page[page.index("\n.pills{"):].split("}", 1)[0]
        self.assertIn("overflow-y:hidden", rule)
        self.assertIn("touch-action:pan-x", rule)


if __name__ == "__main__":
    unittest.main(verbosity=2)
