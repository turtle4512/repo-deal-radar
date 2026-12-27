"""`python3 server.py --demo` 用的示例数据，全是编造的：项目、账号、产品、优惠码、链接都不存在。

- 仓库主人叫 example--demo：GitHub 账号不许有连续两个连字符，所以不会撞到真人。
- 账号名超过 15 个字符：X 的账号名最长 15 个，同样不会撞到真人。
- 链接都在 .example 域名下，这个域名专门留给示例用，打不开是正常的。
- 日期按「现在」往回算，什么时候打开都有「今天」「昨天」和「已过期」。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import radar_config

PEOPLE = {"a": "demo_account_example_a", "b": "demo_account_example_b", "c": "demo_account_example_c"}


def _ago(hours: float) -> str:
    at = datetime.now(timezone.utc) - timedelta(hours=hours)
    return at.isoformat(timespec="seconds").replace("+00:00", "Z")


def _day(offset: int) -> str:
    return (datetime.now(radar_config.TZ).date() + timedelta(days=offset)).isoformat()


# 名字, 星数, 语言, 分类, 一句话, 要点, [(谁, 几小时前, 赞, 说了什么)]
REPOS = (
    ("note-to-slides", 12800, "Python", "AI 工具", "把一篇笔记变成一份幻灯片，本地运行，能换自己的模型",
     ["一条命令出图文幻灯片", "支持任意 OpenAI 兼容接口", "没有网络也能用内置模板"],
     [("a", 1, 320, "这个把笔记转幻灯片的工具挺顺手，十分钟就跑起来了"), ("b", 5, 96, "试了，中文排版比我想的好")]),
    ("tidy-downloads", 940, "Go", "效率", "按规则自动整理下载文件夹，先预览再动手",
     ["规则写在一个文本文件里", "每次移动都能撤销", "单个可执行文件，不用装依赖"],
     [("b", 3, 41, "终于不用手动收拾下载文件夹了")]),
    ("menu-weather", 2300, "Swift", "苹果", "菜单栏里的小天气，只显示下一场雨什么时候来",
     ["占用内存很小", "不要账号，也不收集位置记录"],
     [("c", 9, 150, "菜单栏天气里最安静的一个"), ("a", 26, 77, "同推荐"), ("b", 30, 12, "晚上模式很舒服")]),
    ("pixel-farm", 5600, "Rust", "游戏", "像素风种田小游戏，也是一份游戏编程教程",
     ["每一章对应一个能玩的版本", "素材自带，可以随便改"],
     [("c", 27, 508, "跟着它写完了人生第一个游戏")]),
    ("logtail-ui", 780, "TypeScript", "开发", "在浏览器里看服务器日志，能搜能过滤",
     ["不用改现有服务", "一次能开多个文件"],
     [("a", 52, 33, "排查问题时开着它省了不少来回切窗口")]),
    ("paper-map", 310, "", "其他", "把常去的地方排成一张能打印的手绘风地图",
     ["导出 PDF", "图标可以自己画"],
     [("b", 240, 18, "打印出来贴冰箱上了")]),
)


# 网页来源示例：名字, 星数, 语言, 分类, 一句话, 要点, 来源名, 出处链接, 几小时前
WEB_REPOS = (
    ("feed-digest", 1650, "Python", "效率", "把常看的周刊和论坛合到一份早报，本地生成静态页",
     ["不依赖登录，打开就能抓", "同一仓库跨来源自动合并", "没填 AI 接口时直接显示仓库原介绍"],
     "V2EX", "https://forum.example/t/1001", 2),
)


def repos() -> dict:
    items = []
    for i, (name, stars, lang, cat, summary, points, said) in enumerate(REPOS):
        full = f"example--demo/{name}"
        tweets = [{"id": f"{i}{k}", "url": f"https://social.example/post/{i}{k}", "handle": PEOPLE[who], "name": "示例账号",
                   "avatar": "", "text": f"【示例】{text}", "likes": likes, "at": _ago(hours)}
                  for k, (who, hours, likes, text) in enumerate(said)]
        items.append({
            "repo": full, "url": f"https://github.com/{full}", "owner": "example--demo", "name": name, "stars": stars,
            "language": lang, "gh_desc": "", "pushed_at": _ago(60), "icon": None, "summary": f"【示例】{summary}",
            "points": points, "category": cat, "latest_at": tweets[0]["at"], "tweet_count": len(tweets),
            "recommenders": [t["handle"] for t in tweets], "tweets": tweets,
        })
    for name, stars, lang, cat, summary, points, source, url, hours in WEB_REPOS:
        full = f"example--demo/{name}"
        at = _ago(hours)
        tweets = [{"id": f"web:{url}", "url": url, "source": source, "at": at}]
        items.append({
            "repo": full, "url": f"https://github.com/{full}", "owner": "example--demo", "name": name, "stars": stars,
            "language": lang, "gh_desc": "", "pushed_at": _ago(48), "icon": None, "summary": f"【示例】{summary}",
            "points": points, "category": cat, "latest_at": at, "tweet_count": 1,
            "recommenders": [], "tweets": tweets,
        })
    items.sort(key=lambda it: (it["latest_at"], it["stars"]), reverse=True)
    return {"updated_at": _ago(0), "settings_snapshot": {}, "partial": False, "partial_sources": [],
            "count": len(items), "items": items}


# 产品, 套餐, 内容, 类型, 码, 官方还是第三方, 状态, 截止（几天后，None = 没写）, [(谁, 几小时前, 说法, 原话)]
DEALS = (
    ("示例聊天", "Plus", "首月免费，第二个月起按原价续费", "优惠码", "DEMO-NOT-REAL-1", "official", "working", 5,
     [("a", 2, "received", "刚领到了，付款页显示 0"), ("b", 6, "none", "新账号能用这个码")]),
    ("示例编程助手", "Pro", "学生验证后送一年", "学生/开源福利", "", "official", "official", 40,
     [("c", 8, "official", "官方公告写明学生可以申请")]),
    ("示例云", "", "新用户送 100 元推理赠金，90 天内用完", "云赠金", "", "official", "official", None,
     [("b", 25, "official", "控制台首页有领取入口")]),
    ("示例接口", "Free", "每天 1000 次免费调用，不用绑卡", "免费额度", "", "official", "official", None,
     [("a", 50, "official", "价格页写了长期免费档")]),
    ("示例画图", "", "填码送 50 张出图额度", "优惠码", "DEMO-NOT-REAL-2", "third_party", "unverified", 2,
     [("c", 30, "unverified", "听说有这个码，我还没试")]),
    ("示例翻译", "Team", "五个席位免费用两周", "免费试用", "", "official", "expired", -3,
     [("b", 200, "none", "团队版可以先试两周")]),
)
STATUS = {"working": "有人领到", "official": "官方已公布", "unverified": "未经核实", "expired": "已过期"}
CLAIM = {"received": "原文明说领到了", "official": "官方公布，或原文明说已对照官方页面核实",
         "unverified": "原文自己说没核实", "none": "原文没提"}


def deals() -> dict:
    items = []
    for i, (product, plan, offer, kind, code, link_kind, status, due, said) in enumerate(DEALS):
        url = f"https://deal-{i}.example/claim"
        deadline = "" if due is None else _day(due)
        sources = [{"id": f"demo{i}{k}", "url": f"https://social.example/deal/{i}{k}", "handle": PEOPLE[who],
                    "name": "示例账号", "avatar": "", "text": f"【示例】{text}", "likes": 10 * (k + 1), "at": _ago(hours),
                    "platform": "x", "offer": offer, "claim": claim, "claim_label": CLAIM[claim], "claim_url": url,
                    "code": code, "signal": "working" if claim == "received" else ""}
                   for k, (who, hours, claim, text) in enumerate(said)]
        items.append({
            "id": f"demo{i}", "key": f"demo:{i}", "product": product, "plan": plan, "offer": f"【示例】{offer}",
            "code": code, "codes": [code] if code else [], "campaign": "", "claim_url": url, "link_kind": link_kind,
            "url_risk": "第三方链接（非官方域名）；这是编造的示例" if link_kind == "third_party" else "",
            "who": "这是示例，没有真的优惠", "region": "没写", "deadline": deadline, "expires_at": deadline,
            "steps": ["这里会列出原文写的领取步骤"], "caveats": ["这里会列出自动续费、要绑卡这类注意事项"],
            "type": kind, "status": status, "status_label": STATUS[status], "latest_at": sources[0]["at"],
            "last_working_at": sources[0]["at"] if status == "working" else "", "dead_at": "",
            "expired_at": f"{deadline}T00:00:00Z" if status == "expired" else "", "first_seen": sources[-1]["at"],
            "sources": sources, "tweet_count": len(sources), "logo": "",
            "recommenders": [{"handle": s["handle"], "name": s["name"], "platform": "x", "url": s["url"], "count": 1}
                             for s in sources],
            "recommender_count": len(sources),
        })
    return {"updated_at": _ago(0), "utc_offset": radar_config.UTC_OFFSET, "partial": False, "partial_sources": [],
            "count": len(items), "id_aliases": {}, "items": items}
