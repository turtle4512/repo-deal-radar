#!/usr/bin/env python3
"""GitHub 雷达 · 数据抓取。

默认抓 6 个网页来源（Hacker News、V2EX、阮一峰周刊、HelloGitHub、GitHub 日榜、GitHub 周榜），
X 和 Grok 可选、默认关，都可在 config.json 的 sources 里逐个开关。

把推文里的 t.co 短链和网页里的链接还原成 github.com/<owner>/<repo>，按仓库去重合并推荐；
仓库信息优先走 `gh api`，没装或没登录 gh 时自动走 GitHub 公开接口（限流时说清下一步，不报错退出）；
中文一句话/3 条要点/分类走 AI（aux_ai，已有的仓库不重复调模型；没填 AI 接口时直接显示仓库原介绍）。

产物：public/data.json（原子替换）；缓存：data/cache/*.json（t.co / 仓库 / 作者 / AI 结果）。
只用标准库。
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import radar_config

HERE = Path(__file__).resolve().parent
PUBLIC = Path(os.environ.get("GH_RADAR_PUBLIC") or HERE / "public")
DATA = Path(os.environ.get("GH_RADAR_DATA") or HERE / "data")
CACHE = DATA / "cache"
CONFIG = radar_config.CONFIG_FILE
STATE = DATA / "state.json"
OUT = Path(os.environ.get("GH_RADAR_DATA_JSON") or PUBLIC / "data.json")
MEDIA = PUBLIC / "media"
# 同一时刻只跑一轮：开跑写、收尾（含异常/中断）删；server.py 的 POST /api/refresh 认这个锁
LOCK = DATA / "fetch.lock"
STALE_SEC = 45 * 60   # 超过这个时长的锁当成上一轮被 kill -9 留下的
GH = os.environ.get("GH_RADAR_GH") or "gh"

TZ = radar_config.TZ   # 「今天」「截止日」按哪个时区算，见 config.json 的 utc_offset_hours
CATEGORIES = ("AI 工具", "效率", "开发", "游戏", "苹果", "其他")

# github.com/<owner>/<repo> —— owner/repo 只取前两段，后面 /issues /blob 之类忽略
GH_RE = re.compile(r"github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,100})")
TCO_RE = re.compile(r"https?://t\.co/[A-Za-z0-9]+")

# 不是仓库的 github 路径（顶栏导航、功能页、营销页）
RESERVED_OWNERS = {
    "topics", "trending", "features", "marketplace", "sponsors", "settings",
    "collections", "events", "about", "pricing", "login", "join", "organizations",
    "users", "apps", "blog", "readme", "security", "site", "contact", "explore",
    "new", "notifications", "dashboard", "search", "customer-stories", "team",
    "enterprise", "solutions", "resources", "community", "education", "mobile",
    "codespaces", "copilot", "home", "orgs", "account", "sessions", "stars",
    "watching", "issues", "pulls", "gist", "git-guides", "site-policy", "legal",
    "user-attachments",
}
RESERVED_REPOS = {"issues", "pulls", "releases", "tree", "blob", "raw", "wiki", "settings"}

UA = str(radar_config.get("user_agent") or "repo-deal-radar/1.0")

# GitHub 雷达的 6 个网页来源（顺序有意义：榜单放后面，跳过已被其他来源或缓存收过的仓库）
WEB_SOURCES: tuple[tuple[str, str], ...] = (
    ("github-hn", "Hacker News"),
    ("github-v2ex", "V2EX"),
    ("ruanyf-weekly", "阮一峰周刊"),
    ("hellogithub", "HelloGitHub"),
    ("github-trending-daily", "GitHub 日榜"),
    ("github-trending-weekly", "GitHub 周榜"),
)

# X 抓取靠用户自备的命令行工具，本仓库不带。要支持的子命令和输出格式见 README「X 来源」
X_CMD = [str(c) for c in radar_config.get("x.command") or []]
GROK_CMD = [str(c) for c in radar_config.get("x.grok_command") or []]
GROK_QUESTION = str(radar_config.get("x.grok_question") or "")
STATUS_ID_RE = re.compile(r"/status(?:es)?/(\d{6,25})")


# ---------------------------------------------------------------- 小工具

def log(msg: str) -> None:
    print(f"[{datetime.now():%m-%d %H:%M:%S}] {msg}", flush=True)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj) -> None:
    """原子写：同目录临时文件 + os.replace。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def run(cmd: list[str], timeout: int = 120) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{(cmd[0])} 失败 ({proc.returncode}): "
                           f"{(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout


def run_json(cmd: list[str], timeout: int = 120):
    out = run(cmd, timeout)
    start = out.find("{")
    arr = out.find("[")
    if start < 0 or (0 <= arr < start):
        start = arr
    if start < 0:
        raise RuntimeError(f"{cmd[0]} 没吐出 JSON")
    return json.loads(out[start:])


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_tw_date(s: str) -> datetime | None:
    """'Mon Nov 09 13:47:00 +0000 2026' -> datetime。"""
    try:
        return datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 设置

DEFAULT_SETTINGS = {
    "min_faves": 0,
    "language": "zh",
    "bloggers": [],
    "discord_push": False,
    "auto_update": True,
}


def load_settings() -> dict:
    """config.json 是出厂默认，data/state.json 是页面里改过的现状（有就以它为准）。"""
    cfg = load_json(CONFIG, {}) or {}
    state = load_json(STATE, {}) or {}
    base = dict(DEFAULT_SETTINGS)
    for src in (cfg, (state.get("settings") or {})):
        for key in ("min_faves", "language", "discord_push", "auto_update"):
            if key in src:
                base[key] = src[key]
        if isinstance(src.get("bloggers"), list) and src["bloggers"]:
            base["bloggers"] = src["bloggers"]
    return base


# ---------------------------------------------------------------- 抓推文

def x_on() -> bool:
    """X 来源开了、也配了命令。"""
    return radar_config.source_on("x") and bool(X_CMD)


def grok_on() -> bool:
    """Grok 补漏开了、也配了命令（还要开着 X，因为要靠 X 命令读原推）。"""
    return x_on() and radar_config.source_on("grok") and bool(GROK_CMD)


def web_sources_on() -> bool:
    """config.json 里至少开了一个 GitHub 网页来源。"""
    return any(radar_config.source_on(key) for key, _ in WEB_SOURCES)


def github_on() -> bool:
    """GitHub 雷达至少有一个来源开着。"""
    return x_on() or web_sources_on()


def search_tweets(query: str, count: int = 40, pages: int = 2,
                  failures: list[str] | None = None) -> list[dict]:
    cmd = [*X_CMD, "search", query, "--type", "top", "--format", "json",
           "-n", str(count)]
    if pages > 1:
        cmd += ["--all", "--max-pages", str(pages)]
    try:
        data = run_json(cmd, timeout=180)
    except Exception as exc:  # noqa: BLE001 —— 单路失败不该毁掉整轮
        log(f"搜索失败 {query}: {exc}")
        if failures is not None:
            failures.append(f"x {query[:60]}")
        return []
    items = data.get("items") if isinstance(data, dict) else data
    return [it for it in (items or []) if isinstance(it, dict) and it.get("id")]


def grok_search_tweets(failures: list[str], question: str = GROK_QUESTION) -> list[dict]:
    """第三路（可选，默认关）：问 Grok 拿推文链接，再逐条读原推。每轮只调 1 次，失败不中断。"""
    if not grok_on():
        return []
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        # 独立启动两个脚本时也串行使用 Grok，进程结束自动释放。
        with (DATA / "grok.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = run_json([*GROK_CMD, question, "--json", "--timeout", "180"], timeout=280)
    except Exception as exc:  # noqa: BLE001
        log(f"Grok 路失败: {str(exc)[:160]}")
        failures.append("grok")
        return []
    if not isinstance(data, dict) or not data.get("ok"):
        why = (data.get("error") if isinstance(data, dict) else None) or "未知原因"
        log(f"Grok 路没成功: {str(why)[:160]}")
        failures.append("grok")
        return []
    if not isinstance(data.get("status_links"), list):
        failures.append("grok")
        return []
    links = [str(l.get("url") or "") for l in (data.get("status_links") or [])
             if isinstance(l, dict)]
    ids = []
    for url in links:
        m = STATUS_ID_RE.search(url)
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    log(f"Grok 给了 {len(ids)} 条推文链接")
    out: list[dict] = []
    for sid in ids[:15]:  # 逐条读原推，别把轮次拖太长
        try:
            d = run_json([*X_CMD, "tweet", sid, "--format", "json"], timeout=45)
            if not isinstance(d, dict) or not isinstance(d.get("text"), str) or not d["text"]:
                raise ValueError("原推正文缺失")
            if not isinstance(d.get("user") or {}, dict):
                raise ValueError("原推格式不完整")
            likes = int(d.get("likeCount") or 0)
        except Exception as exc:  # noqa: BLE001 —— 单条失败不影响其余
            if "grok" not in failures:
                failures.append("grok")
            log(f"读推文 {sid} 失败: {str(exc)[:100]}")
            continue
        user = d.get("user") or {}
        out.append({
            "id": str(d.get("id") or sid),
            "text": d.get("text") or "",
            "likeCount": likes,
            "createdAt": d.get("createdAt") or "",
            "user": {"screenName": user.get("screenName") or "",
                     "name": user.get("name") or "",
                     "restId": user.get("restId") or user.get("id") or ""},
        })
    if not out and "grok" not in failures:
        failures.append("grok")
    return out


SHORTLINK_KEYWORDS = str(radar_config.get("x.shortlink_keywords") or "github")
THREAD_LIMIT = 15  # 每轮最多查 15 条 thread


def shortlink_search_tweets(min_faves: int, tco_cache: dict,
                            failures: list[str]) -> list[dict]:
    """第四路：链接藏在 t.co 短链或作者回复里的推文。

    `url:github.com` 搜不到正文只有短链的推文，这里反着搜 `-url:github.com`，
    阈值自己抬到 4 倍（最少 200 赞）压噪音 —— 设置里的 min_faves 只影响页面显示，
    但这一路没有门槛会全是噪音，所以保留自己的下限。每条推文先展开 t.co 找 github 仓库，
    正文没有的用 `thread` 子命令看作者本人的回复里有没有；找到就把链接补进
    正文，让后面的按仓库归并自然接住。失败只记日志 + partial 标记。"""
    favs = max(200, min_faves * 4)
    query = f"lang:zh min_faves:{favs} {SHORTLINK_KEYWORDS} -url:github.com"
    got = search_tweets(query, count=40, pages=2)
    if not got:
        # -url: 可能不被支持，去掉重试一次，靠主流程去重
        log("第四路 -url: 无结果，去掉重试")
        query = f"lang:zh min_faves:{favs} {SHORTLINK_KEYWORDS}"
        got = search_tweets(query, count=40, pages=2)
    if not got:
        log("第四路没有搜到推文")
        failures.append("shortlink")
        return []
    log(f"第四路搜到 {len(got)} 条，展开 t.co")
    out: list[dict] = []
    thread_used = 0
    for tw in got:
        text = tw.get("text") or ""
        resolved = resolve_links(TCO_RE.findall(text), tco_cache)
        repos: list[str] = []
        for m in GH_RE.finditer(text):
            r = repo_from_url(m.group(0))
            if r and r.lower() not in [x.lower() for x in repos]:
                repos.append(r)
        if not repos:
            for link, final in resolved.items():
                r = repo_from_url(final)
                if r and r.lower() not in [x.lower() for x in repos]:
                    repos.append(r)
        if not repos and thread_used < THREAD_LIMIT:
            thread_used += 1
            repos = repos_from_thread(str(tw["id"]),
                                      (tw.get("user") or {}).get("screenName") or "")
        if not repos:
            continue
        # 把找到的仓库链接补进正文，主流程按仓库归并时就能接住
        tw["text"] = text + " " + " ".join(f"https://github.com/{r}" for r in repos)
        out.append(tw)
    log(f"第四路命中 {len(out)} 条带 github 短链/回复链的推文")
    if not out:
        failures.append("shortlink")
    return out


def repos_from_thread(tweet_id: str, author_handle: str) -> list[str]:
    """看作者本人的回复里有没有 github 链接（返回 JSON 列表）。"""
    try:
        data = run_json([*X_CMD, "thread", tweet_id, "--format", "json"], timeout=60)
    except Exception as exc:  # noqa: BLE001 —— 单条失败不影响其余
        log(f"读回复 {tweet_id} 失败: {str(exc)[:100]}")
        return []
    replies = data if isinstance(data, list) else (data.get("items") or []
                                                   if isinstance(data, dict) else [])
    repos: list[str] = []
    for rep in replies:
        if not isinstance(rep, dict):
            continue
        u = rep.get("user") or {}
        if author_handle and (u.get("screenName") or "").lower() != author_handle.lower():
            continue  # 只要作者本人的回复
        for m in GH_RE.finditer(rep.get("text") or ""):
            r = repo_from_url(m.group(0))
            if r and r.lower() not in [x.lower() for x in repos]:
                repos.append(r)
    return repos


def resolve_tco(url: str, cache: dict) -> str:
    """跟跳转拿到最终地址；失败回空串。"""
    hit = cache.get(url)
    if isinstance(hit, str):
        return hit
    final = ""
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as resp:
                final = resp.geturl() or ""
            break
        except Exception:  # noqa: BLE001
            continue
    cache[url] = final
    return final


def resolve_links(urls: list[str], cache: dict) -> dict[str, str]:
    todo = [u for u in dict.fromkeys(urls) if u not in cache]
    if todo:
        log(f"跟 t.co 跳转 {len(todo)} 条")
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda u: resolve_tco(u, cache), todo))
    return {u: cache.get(u, "") for u in urls}


def repo_from_url(url: str) -> str | None:
    if not url:
        return None
    m = GH_RE.search(url)
    if not m:
        return None
    owner, name = m.group(1), m.group(2)
    if owner.lower() in RESERVED_OWNERS or name.lower() in RESERVED_REPOS:
        return None
    if name.endswith(".git"):
        name = name[:-4]
    if not name or name.startswith("."):
        return None
    return f"{owner}/{name}"


# ---------------------------------------------------------------- 仓库信息

_GH_LOCK = threading.Lock()
_GH_STATE: dict = {"use_public": False, "rate_limited": False, "rate_limit_msg": "", "bad_token": False}
# 不带令牌走公开接口时，这么近查过的仓库直接用缓存：每小时只有 60 次，要留给还没抓到的
PUBLIC_REFRESH_SEC = 12 * 3600


def reset_gh_state() -> None:
    """新一轮抓取前重置 GitHub API 状态（gh 降级/限流标记只管当前轮）。"""
    with _GH_LOCK:
        _GH_STATE["use_public"] = False
        _GH_STATE["rate_limited"] = False
        _GH_STATE["rate_limit_msg"] = ""
        _GH_STATE["bad_token"] = False


def _token() -> str:
    """环境变量里的 GitHub 令牌；这一轮已经被拒过就当没有。"""
    if _GH_STATE["bad_token"]:
        return ""
    return (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()


def _fresh_enough(entry: dict) -> bool:
    """不带令牌的公开接口模式下，缓存还新就不花额度去刷星数。"""
    if not _GH_STATE["use_public"] or _token():
        return False
    try:
        at = datetime.fromisoformat(str(entry.get("at") or "").replace("Z", "+00:00"))
        return 0 <= (datetime.now(timezone.utc) - at).total_seconds() < PUBLIC_REFRESH_SEC
    except (ValueError, TypeError):
        return False


def _format_repo(d) -> dict | None:
    if not isinstance(d, dict) or not d.get("full_name"):
        return None
    return {
        "repo": d["full_name"],
        "url": d.get("html_url") or f"https://github.com/{d['full_name']}",
        "stars": int(d.get("stargazers_count") or 0),
        "language": d.get("language") or "",
        "gh_desc": (d.get("description") or "").strip(),
        "pushed_at": d.get("pushed_at") or "",
        "archived": bool(d.get("archived")),
    }


def _switch_to_public(reason: str) -> None:
    first = False
    with _GH_LOCK:
        if not _GH_STATE["use_public"]:
            _GH_STATE["use_public"] = True
            first = True
    if first:
        has_tok = bool(_token())
        quota = "带令牌每小时 5000 次" if has_tok else "未登录每小时 60 次"
        log(f"{reason}，改走 GitHub 公开接口（{quota}）")


def _mark_rate_limited(msg: str) -> None:
    first = False
    with _GH_LOCK:
        if not _GH_STATE["rate_limited"]:
            _GH_STATE["rate_limited"] = True
            _GH_STATE["rate_limit_msg"] = msg
            first = True
    if first:
        log(msg)


def _rate_limit_hint(reset_epoch: str = "", via_gh: bool = False) -> str:
    when = ""
    if reset_epoch and reset_epoch.isdigit():
        try:
            # 和日志开头的时间一样按本机时区，不跟 utc_offset_hours 走
            when = f"，预计 {datetime.fromtimestamp(int(reset_epoch)):%H:%M} 恢复"
        except (OSError, OverflowError, ValueError):
            when = ""
    if via_gh:
        return (f"GitHub 接口触发限流{when}。没缓存过的仓库本轮先跳过，缓存过的沿用上次星数，已抓到的照常保存。"
                "下一步：等限流恢复后再跑一次")
    return (f"GitHub 公开接口触发限流（未登录每小时 60 次{when}）。没缓存过的仓库本轮先跳过，缓存过的沿用上次星数，已抓到的照常保存。"
            "下一步：① 等恢复后再跑一次（会自动复用缓存接着补齐）；"
            "② 安装 GitHub CLI（https://cli.github.com）并运行 gh auth login（每小时 5000 次）；"
            "③ 或在环境变量（或 .env）里设置 GITHUB_TOKEN")


def _public_gh_repo(full: str) -> dict | None:
    url = f"https://api.github.com/repos/{full}"
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    tok = _token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        return _format_repo(d)
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read(1000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        if exc.code == 401 and tok:
            with _GH_LOCK:
                first = not _GH_STATE["bad_token"]
                _GH_STATE["bad_token"] = True
            if first:
                log("GITHUB_TOKEN / GH_TOKEN 无效或过期，这一轮不带令牌访问（每小时 60 次）。换一个新令牌或删掉它")
            return _public_gh_repo(full)
        rem = (exc.headers.get("X-RateLimit-Remaining") or "").strip() if exc.headers else ""
        reset = (exc.headers.get("X-RateLimit-Reset") or "").strip() if exc.headers else ""
        if exc.code == 429 or (exc.code == 403 and (rem == "0" or "rate limit" in raw.lower())):
            _mark_rate_limited(_rate_limit_hint(reset, via_gh=bool(tok)))
            return None
        if exc.code != 404:
            log(f"GitHub 公开接口失败 {full}: HTTP {exc.code}")
        return None
    except Exception as exc:  # noqa: BLE001
        log(f"GitHub 公开接口失败 {full}: {str(exc)[:120]}")
        return None


def gh_repo(full: str) -> dict | None:
    """查仓库元数据：优先 `gh api`，没装或没登录 gh 时自动走 GitHub 公开接口，限流不报错退出。"""
    with _GH_LOCK:
        if _GH_STATE["rate_limited"]:
            return None
        use_public = _GH_STATE["use_public"]
    if use_public:
        return _public_gh_repo(full)
    try:
        proc = subprocess.run([GH, "api", f"repos/{full}"], capture_output=True, text=True, timeout=45)
    except FileNotFoundError:
        _switch_to_public("没装 GitHub CLI（gh）")
        return _public_gh_repo(full)
    except Exception as exc:  # noqa: BLE001
        log(f"gh api 失败 {full}: {str(exc)[:120]}")
        return None
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        low = err.lower()
        if (proc.returncode == 4 or "gh auth login" in low or "not logged" in low
                or "http 401" in low or "authentication" in low or "to get started with github cli" in low):
            _switch_to_public("GitHub CLI（gh）未登录或登录过期")
            return _public_gh_repo(full)
        if "rate limit" in low or "http 429" in low or ("http 403" in low and "limit" in low):
            _mark_rate_limited(_rate_limit_hint(via_gh=True))
            return None
        log(f"gh api 失败 {full}: {err[:120]}")
        return None
    try:
        out = proc.stdout
        start = out.find("{")
        if start < 0:
            return None
        d = json.loads(out[start:])
    except ValueError:
        return None
    return _format_repo(d)


def og_image(full: str) -> str:
    return f"https://opengraph.githubassets.com/1/{full}"


def png_pixels(blob: bytes) -> tuple[int, int, set[tuple[int, int, int]]] | None:
    """只认 8bit RGB(A) 非隔行 PNG：返回 (宽, 高, 不同颜色集合)；其他格式返回 None。"""
    import struct
    import zlib
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, hdr = 8, [], None
    while pos + 8 <= len(blob):
        n, typ = struct.unpack(">I4s", blob[pos:pos + 8])
        body = blob[pos + 8:pos + 8 + n]
        if typ == b"IHDR":
            hdr = struct.unpack(">IIBBBBB", body[:13])
        elif typ == b"IDAT":
            idat.append(body)
        pos += 12 + n
    if not hdr or hdr[2] != 8 or hdr[3] not in (2, 6) or hdr[6] != 0:
        return None
    w, h, bpp = hdr[0], hdr[1], 3 if hdr[3] == 2 else 4
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    prev = bytearray(stride)
    colors: set[tuple[int, int, int]] = set()
    for y in range(h):
        ft = raw[y * (stride + 1)]
        cur = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = cur[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 1:
                cur[i] = (cur[i] + a) & 255
            elif ft == 2:
                cur[i] = (cur[i] + b) & 255
            elif ft == 3:
                cur[i] = (cur[i] + ((a + b) >> 1)) & 255
            elif ft == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                cur[i] = (cur[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        colors.update(zip(cur[0::bpp], cur[1::bpp], cur[2::bpp]))
        prev = cur
        if len(colors) > 3:
            break
    return w, h, colors


def is_identicon(path: Path) -> bool:
    """GitHub 默认头像：420×420、只有 (240,240,240) 底色 + 一种前景色。"""
    try:
        got = png_pixels(path.read_bytes())
    except Exception:  # noqa: BLE001
        return False
    if not got:
        return False
    w, h, colors = got
    return w == h == 420 and len(colors) == 2 and (240, 240, 240) in colors


def repo_thumb(full: str) -> str | None:
    """列表/详情的仓库图标。默认 identicon 返回 None，前端画「语言色 + 首字母」方块。"""
    owner = full.split("/")[0]
    key = owner.lower()
    cache_file = CACHE / "identicons.json"
    verdicts = load_json(cache_file, {}) or {}
    dest = MEDIA / f"av-{safe_name(owner)}.png"
    if key in verdicts and verdicts[key]:
        return None
    got = local_image(f"https://github.com/{owner}.png?size=160", dest.name)
    if got.startswith("media/"):
        if is_identicon(dest):
            dest.unlink(missing_ok=True)
            verdicts[key] = True
            write_json(cache_file, verdicts)
            return None
        return got
    return local_image(og_image(full), f"og-{safe_name(full.replace('/', '__'))}.png")


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", s).strip("-").lower()


def download(url: str, dest: Path, timeout: int = 30) -> bool:
    """下载一张图到 public/media/（已有就跳过）。失败返回 False，调用方回落到远程地址。"""
    if not url:
        return False
    if dest.exists() and dest.stat().st_size > 0:
        return True
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            blob = resp.read()
        if not blob or len(blob) < 200:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + f".tmp{os.getpid()}")
        tmp.write_bytes(blob)
        os.replace(tmp, dest)
        return True
    except Exception:  # noqa: BLE001 —— 图下不下来不影响主流程
        return False


def local_image(url: str, dest_name: str) -> str:
    """成功本地化就返回相对路径，否则回远程 URL。"""
    dest = MEDIA / dest_name
    if download(url, dest):
        return "media/" + dest_name
    return url


# ---------------------------------------------------------------- 作者信息

def fetch_user(tweet_id: str, handle_hint: str, cache: dict) -> dict:
    """推文搜索里只有 user.id，没有账号名 —— 先读整条推文拿 screenName，
    再用 `user` 子命令拿完整头像（按 user.id 缓存）。"""
    out = {"handle": handle_hint or "", "name": "", "avatar": ""}
    if handle_hint:
        cached = cache.get(handle_hint)
        if isinstance(cached, dict):
            return {**out, **cached}
        try:
            d = run_json([*X_CMD, "user", handle_hint, "--format", "json"], timeout=45)
            out = {"handle": d.get("screenName") or handle_hint,
                   "name": d.get("name") or "",
                   "avatar": d.get("profileImageUrl") or ""}
        except Exception as exc:  # noqa: BLE001
            log(f"读作者 {handle_hint} 失败: {str(exc)[:100]}")
        cache[handle_hint] = out
        return out
    try:
        d = run_json([*X_CMD, "tweet", tweet_id, "--format", "json"], timeout=45)
        u = d.get("user") or {}
        out = {"handle": u.get("screenName") or "",
               "name": u.get("name") or "",
               "avatar": u.get("profileImageUrl") or ""}
    except Exception as exc:  # noqa: BLE001
        log(f"读推文 {tweet_id} 失败: {str(exc)[:100]}")
    return out


# ---------------------------------------------------------------- AI 摘要

# 默认用仓库里的 aux_ai.py；想换成自己的同名模块，把它所在目录写进 GH_RADAR_AUX_AI_DIR
AUX_AI_DIR = Path(os.environ.get("GH_RADAR_AUX_AI_DIR") or HERE)

PROMPT = """你是给中文读者做 GitHub 项目卡片的人。下面给你几个仓库（JSON 数组），
每条已经给了仓库名、GitHub 官方英文描述、主语言、星数，以及推荐它的推文原文。

为每个仓库写：
- "summary"：中文一句话，25-40 字，说清「它是什么 + 能拿来干什么」，不要营销腔，不要重复「开源」二字；
- "points"：3 条中文要点，每条 12-30 字，写具体能力/亮点/上手方式，不要空话；
- "category"：只能从这里选一个：AI 工具 / 效率 / 开发 / 游戏 / 苹果 / 其他。
  例：AI 模型或 agent 相关 = AI 工具；自动化脚本、笔记、下载、监控 = 效率；
  库、框架、CLI、爬虫、DevOps = 开发；macOS/iOS 专属或原生应用 = 苹果；游戏及其工具 = 游戏。

只输出 JSON 数组，不要 markdown 代码块，不要解释。格式：
[{{"repo":"owner/name","summary":"…","points":["…","…","…"],"category":"…"}}]

仓库：
{payload}
"""


def _aux_ai():
    if str(AUX_AI_DIR) not in sys.path:
        sys.path.insert(0, str(AUX_AI_DIR))
    import aux_ai
    return aux_ai


def ai_ready() -> bool:
    """AI 接口配了没有。换成自己的 aux_ai、又没写 configured() 的，当作配好了。"""
    check = getattr(_aux_ai(), "configured", None)
    return bool(check("text")) if check else True


def ai_chat(prompt: str, timeout: int = 180, extra: dict | None = None) -> str:
    """用 AI 问一段文字，返回原文（可能不是 JSON）。失败抛异常给调用方兜底。"""
    aux_ai = _aux_ai()
    r = aux_ai.chat("repo-deal-radar", "text",
                    [{"role": "user", "content": prompt}],
                    timeout=timeout, extra=extra)
    return str(r.get("text") or "").strip()


def ai_enrich(batch: list[dict]) -> dict[str, dict]:
    payload = json.dumps(batch, ensure_ascii=False, indent=1)
    try:
        text = ai_chat(PROMPT.format(payload=payload))
    except Exception as exc:  # noqa: BLE001
        log(f"AI 摘要失败（{len(batch)} 个仓库）: {str(exc)[:160]}")
        return {}
    if not text:
        return {}
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        log("AI 返回不是 JSON 数组，跳过")
        return {}
    try:
        rows = json.loads(text[start:end + 1])
    except ValueError:
        log("AI 返回 JSON 解析失败，跳过")
        return {}
    out: dict[str, dict] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        repo = str(row.get("repo") or "").strip()
        if not repo:
            continue
        summary = str(row.get("summary") or "").strip()
        points = [str(p).strip() for p in (row.get("points") or []) if str(p).strip()][:3]
        cat = str(row.get("category") or "").strip()
        if cat not in CATEGORIES:
            cat = "其他"
        if summary:
            out[repo.lower()] = {"summary": summary, "points": points, "category": cat}
    return out


CAT_RULES = (
    ("AI 工具", ("ai", "llm", "gpt", "agent", "model", "prompt", "diffusion", "ml", "rag", "mcp", "claude")),
    ("苹果", ("ios", "macos", "swift", "iphone", "mac", "apple", "ipad")),
    ("游戏", ("game", "play", "emulator", "unity", "steam")),
    ("效率", ("tool", "cli", "monitor", "bot", "script", "note", "download", "automation", "workflow")),
    ("开发", ("framework", "library", "sdk", "compiler", "database", "server", "api", "devops", "kubernetes")),
)


def guess_category(info: dict) -> str:
    hay = " ".join([info.get("repo", ""), info.get("gh_desc", ""),
                    info.get("language", "")]).lower()
    for cat, keys in CAT_RULES:
        if any(k in hay for k in keys):
            return cat
    return "其他"


def fallback_summary(info: dict, tweets: list[dict]) -> str:
    desc = " ".join((info.get("gh_desc") or "").split())
    if desc:
        return desc if len(desc) <= 140 else desc[:138].rstrip() + "…"
    first_text = next((str(t.get("text") or "") for t in (tweets or []) if isinstance(t, dict) and t.get("text")), "")
    text = re.sub(r"https?://\S+", "", first_text).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:80] or info.get("repo", "")


def build_enrich_queue(new_infos: list[dict], tweets_by_repo: dict, cache: dict) -> None:
    """新仓库批量问 AI（每批 6 个），结果写进缓存。"""
    batch_size = 6
    for i in range(0, len(new_infos), batch_size):
        chunk = new_infos[i:i + batch_size]
        payload = []
        for info in chunk:
            tw = tweets_by_repo.get(info["repo"].lower(), [])
            payload.append({
                "repo": info["repo"],
                "github_description": info.get("gh_desc", ""),
                "language": info.get("language", ""),
                "stars": info.get("stars", 0),
                "tweets": [t.get("text", "")[:400] for t in tw if t.get("text")][:2],
            })
        log(f"AI 摘要第 {i // batch_size + 1} 批：{', '.join(x['repo'] for x in chunk)}")
        got = ai_enrich(payload)
        for info in chunk:
            hit = got.get(info["repo"].lower())
            if hit:
                cache[info["repo"].lower()] = hit
        # 没拿到结果的也记一条兜底，避免下次整批重问
    write_json(CACHE / "ai.json", cache)


# ---------------------------------------------------------------- 主流程

def lock_holder() -> int | None:
    """锁里记的 pid；锁不在、过期（被 kill -9 的僵尸锁）就当没人跑。"""
    try:
        age = time.time() - LOCK.stat().st_mtime
        if age >= STALE_SEC:
            return None
        pid = int(json.loads(LOCK.read_text(encoding="utf-8")).get("pid") or 0)
    except (OSError, ValueError, TypeError):
        return None
    if not pid or pid == os.getpid():
        return None
    try:
        os.kill(pid, 0)          # 进程还在（活着或被别人的僵尸 pid 占着）就别开第二轮
    except OSError:
        return None
    return pid


def main() -> int:
    """写锁 → 真跑一轮 → 不管成没成都把锁删掉。锁已在而且那轮的 pid 还活着就直接退。"""
    holder = lock_holder()
    if holder:
        log(f"已有一轮在跑（pid {holder}），这轮跳过")
        return 0
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        LOCK.write_text(json.dumps({"pid": os.getpid(), "started_at": iso(datetime.now(timezone.utc))}),
                        encoding="utf-8")
    except OSError as err:
        log(f"写锁失败（不拦着继续）：{err}")
    rc = 0
    github_ran = False
    try:
        if github_on():
            github_ran = True
            rc = fetch_round()
        else:
            log("GitHub 雷达的来源全关着（config.json 的 sources），这一轮不抓，原有数据不动")
    finally:
        try:
            LOCK.unlink()
        except OSError:
            pass
    # 羊毛雷达跟着收尾跑，失败只记日志，不影响 GitHub 这边
    try:
        import fetch_deals
        rc = fetch_deals.main(from_fetch=github_ran) or rc
    except Exception as exc:  # noqa: BLE001
        log(f"羊毛雷达这轮失败（不影响 GitHub）：{str(exc)[:200]}")
    return rc


# ---------------------------------------------------------------- 网页来源

def web_repos(text: str):
    for match in re.finditer(r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", text, re.I):
        repo = repo_from_url("github.com/" + match[0].split("/", 3)[3].rstrip("."))
        if repo:
            yield repo


def trending(web, ctx, period: str):
    url = f"https://github.com/trending?since={period}"
    page = web.fetch_page(ctx, url)
    paths = re.findall(r"""<h2\b[^>]*>\s*<a\b[^>]*\bhref=["'](/[^/"']+/[^/"']+)["']""", page, re.I)
    if not paths:
        raise web.SourceError("热榜格式变化")
    for path in paths:
        for repo in web_repos("https://github.com" + path):
            yield repo, url, None


def hn_projects(web):
    for oid, hit in web.hn_stories(["github.com"], "points>=20", url_only=True).items():
        link = hit.get("url") or ""
        if not re.match(r"^https?://github\.com/", link, re.I) or int(hit.get("points") or 0) < 20:
            continue
        for repo in web_repos(link.split("?", 1)[0].split("#", 1)[0]):
            yield repo, f"https://news.ycombinator.com/item?id={oid}", hit.get("created_at_i")


def v2ex_projects(web):
    for tid, row in web.v2ex_topics(["https://www.v2ex.com/api/topics/show.json?node_name=create"]).items():
        if (row.get("node") or {}).get("name", "create") != "create":
            continue
        for repo in web_repos("\n".join(row.get(k) or "" for k in ("title", "content", "content_rendered"))):
            yield repo, f"https://www.v2ex.com/t/{tid}", row.get("created")


def magazine_projects(web, ctx, slug: str, pattern: str, count: int):
    base = f"https://raw.githubusercontent.com/{slug}/master/"
    index = web.fetch_page(ctx, base + "README.md")
    paths = sorted(set(re.findall(pattern, index)), key=lambda p: int(re.search(r"\d+", p)[0]),
                   reverse=True)[:count]
    incomplete = len(paths) < count
    for path in paths:
        try:
            page = web.fetch_page(ctx, base + path)
        except web.SourceError:
            incomplete = True
            continue
        repos = [repo for repo in web_repos(page) if repo.lower() != slug.lower()]
        if not repos:
            incomplete = True
        for repo in repos:
            yield repo, f"https://github.com/{slug}/blob/master/{path}", None
    if incomplete:
        raise web.SourceError("期刊未抓全")


def add_web_projects(by_repo, prev, repo_cache, failures):
    import fetch_deals as web

    ctx = web.Ctx({}, {})
    collectors = {
        "github-hn": lambda: hn_projects(web),
        "github-v2ex": lambda: v2ex_projects(web),
        "ruanyf-weekly": lambda: magazine_projects(web, ctx, "ruanyf/weekly", r"docs/issue-\d+\.md", 2),
        "hellogithub": lambda: magazine_projects(web, ctx, "521xueweihan/HelloGitHub", r"content/HelloGitHub\d+\.md", 1),
        "github-trending-daily": lambda: trending(web, ctx, "daily"),
        "github-trending-weekly": lambda: trending(web, ctx, "weekly"),
    }
    old = {it["repo"].lower(): it for it in prev.get("items", []) if isinstance(it, dict) and it.get("repo")}
    now = datetime.now(timezone.utc)
    for cfg_key, name in WEB_SOURCES:
        if not radar_config.source_on(cfg_key):
            continue
        collect = collectors[cfg_key]
        found, accepted = set(), 0
        try:
            for repo, url, stamp in collect():
                key = repo.lower()
                if key in found:
                    continue
                found.add(key)
                if accepted >= 30:
                    continue
                canonical = (repo_cache.get(key, {}).get("info") or {}).get("repo", key).lower()
                if name.startswith("GitHub ") and (
                    key in old or key in repo_cache or key in by_repo
                    or canonical in old or canonical in repo_cache or canonical in by_repo
                ):
                    continue
                # 无发帖时间的榜单/期刊保留首次发现时间，重复抓取不顶帖。
                uid = f"web:{url}"
                prev_item = old.get(canonical) or old.get(key) or {}
                previous = next((t for t in prev_item.get("tweets", []) if t.get("id") == uid), None)
                at = now
                if stamp:
                    try:
                        at = datetime.fromtimestamp(int(stamp), timezone.utc)
                    except (TypeError, ValueError, OSError, OverflowError):
                        at = now
                if previous and previous.get("at"):
                    try:
                        at = datetime.fromisoformat(str(previous["at"]).replace("Z", "+00:00"))
                    except ValueError:
                        pass
                by_repo.setdefault(key, []).append({
                    "repo_hint": repo, "id": uid, "source": name, "url": url,
                    "at": iso(at), "_sort": at.timestamp(),
                })
                accepted += 1
        except Exception as exc:  # noqa: BLE001 —— 单源失败其余照常
            failures.append(name)
            log(f"{name} 未抓全：{type(exc).__name__}")
        log(f"{name} 命中 {len(found)} 个仓库，收录候选 {accepted} 个")


def fetch_round() -> int:
    started = time.monotonic()
    reset_gh_state()
    settings = load_settings()
    PUBLIC.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)

    tco_cache = load_json(CACHE / "tco.json", {}) or {}
    repo_cache = load_json(CACHE / "repos.json", {}) or {}
    user_cache = load_json(CACHE / "users.json", {}) or {}
    ai_cache = load_json(CACHE / "ai.json", {}) or {}

    min_faves = int(settings.get("min_faves") or 0)
    lang = str(settings.get("language") or "zh").strip()

    tweets: dict[str, dict] = {}
    failures: list[str] = []
    by_repo: dict[str, list[dict]] = {}

    if x_on():
        # 全站搜索全收，不带 min_faves：设置里那个值是页面上的显示门槛（低于它的不显示），
        # 不参与抓取。短链那一路自己带 200 赞下限（见 shortlink_search_tweets）。
        queries: list[tuple[str, int]] = []
        q = "url:github.com"
        if lang and lang != "all":
            q += f" lang:{lang}"
        queries.append((q, 2))
        for b in settings.get("bloggers") or []:
            handle = str(b.get("handle") or "").strip().lstrip("@")
            if handle and b.get("enabled", True):
                queries.append((f"from:{handle} url:github.com", 1))

        for query, pages in queries:
            log(f"搜索：{query}")
            for tw in search_tweets(query, count=40, pages=pages, failures=failures):
                tweets.setdefault(str(tw["id"]), tw)
        # 第三路：Grok 补漏（默认关）
        if grok_on():
            log("Grok 补漏搜索")
            for tw in grok_search_tweets(failures):
                tweets.setdefault(str(tw["id"]), tw)
        # 第四路：链接藏在短链/作者回复里的高赞推文
        log("短链补漏搜索")
        for tw in shortlink_search_tweets(min_faves, tco_cache, failures):
            tid = str(tw["id"])
            if tid in tweets:  # 前几路已收过：把补到的 github 链接并进旧正文，别丢归并线索
                for m in GH_RE.finditer(tw["text"]):
                    if m.group(0) not in tweets[tid]["text"]:
                        tweets[tid]["text"] += " " + m.group(0)
            else:
                tweets[tid] = tw
        log(f"去重后 {len(tweets)} 条推文")

        # t.co 跟跳转
        all_links: list[str] = []
        for tw in tweets.values():
            all_links += TCO_RE.findall(tw.get("text") or "")
        resolved = resolve_links(all_links, tco_cache)
        write_json(CACHE / "tco.json", {k: v for k, v in tco_cache.items() if v})

        # 按仓库归并推文
        for tw in tweets.values():
            text = tw.get("text") or ""
            repos: list[str] = []
            for link in TCO_RE.findall(text):
                r = repo_from_url(resolved.get(link, ""))
                if r and r.lower() not in [x.lower() for x in repos]:
                    repos.append(r)
            if not repos:  # 推文里直接写 github.com/... 的情况
                for m in GH_RE.finditer(text):
                    r = repo_from_url(m.group(0))
                    if r and r.lower() not in [x.lower() for x in repos]:
                        repos.append(r)
            likes = int(tw.get("likeCount") or 0)
            at = parse_tw_date(tw.get("createdAt") or "")
            for repo in repos:
                by_repo.setdefault(repo.lower(), []).append({
                    "repo_hint": repo,
                    "id": str(tw["id"]),
                    "text": text,
                    "likes": likes,
                    "at": iso(at) if at else "",
                    "_sort": at.timestamp() if at else 0,
                })
        log(f"X 命中 {len(by_repo)} 个仓库")

    prev = load_json(OUT, {}) or {}
    add_web_projects(by_repo, prev, repo_cache, failures)

    # 仓库信息（刷新星数，失败或限流回落缓存；不带令牌时刚查过的不重查）
    infos: dict[str, dict] = {}
    def load_repo(item: tuple[str, list[dict]]):
        key, tws = item
        full = tws[0]["repo_hint"]
        cached = repo_cache.get(key) or {}
        if cached.get("info") and _fresh_enough(cached):
            return key, cached["info"]
        info = gh_repo(full)
        if info:
            repo_cache[key] = {"info": info, "at": iso(datetime.now(timezone.utc))}
        else:
            info = cached.get("info")
        return key, info

    skipped_rl = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        # 没缓存过的先查，其余从最久没查的开始：额度不够时，再跑一次能接着补齐
        queue = sorted(by_repo.items(), key=lambda kv: str((repo_cache.get(kv[0]) or {}).get("at") or ""))
        for key, info in pool.map(load_repo, queue):
            if info:
                infos[key] = info
            elif _GH_STATE["rate_limited"]:
                skipped_rl += 1
            else:
                log(f"跳过（拿不到仓库信息）：{by_repo[key][0]['repo_hint']}")
    if skipped_rl:   # 只刷新星数没刷到的不算没抓全：项目一个没少
        log(f"因限流跳过了 {skipped_rl} 个未缓存仓库，已拿到信息的 {len(infos)} 个照常保存")
        failures.append("GitHub API 限流")
    # GitHub 会把旧地址重定向到改名后的仓库。合并别名后再查 AI 缓存、拼推荐。
    aliases: dict[str, str] = {}
    for old_key, entry in repo_cache.items():
        canon = ((entry or {}).get("info") or {}).get("repo", "").lower()
        if canon and canon != old_key:
            aliases.setdefault(old_key, canon)
    for key, info in list(infos.items()):
        canonical = info["repo"].lower()
        if canonical == key:
            continue
        aliases[key] = canonical
        infos.pop(key)
        infos.setdefault(canonical, info)
        current = by_repo.setdefault(canonical, [])
        seen_ids = {t["id"] for t in current}
        for tw in by_repo.pop(key):
            if tw["id"] not in seen_ids:
                current.append(tw)
                seen_ids.add(tw["id"])
        if key in repo_cache:
            repo_cache.setdefault(canonical, repo_cache[key])
        if key in ai_cache and canonical not in ai_cache:
            ai_cache[canonical] = ai_cache[key]
    write_json(CACHE / "repos.json", repo_cache)
    log(f"仓库信息 {len(infos)} 个")

    # 新仓库问 AI（已有缓存的不再调模型；没填 AI 接口则用仓库原介绍）
    new_infos = [infos[k] for k in infos if k not in ai_cache]
    if new_infos and not ai_ready():
        log("AI 接口没配置，新仓库先用 GitHub 自带的描述")
    elif new_infos:
        tweets_by_repo = {k: sorted(v, key=lambda t: -t["_sort"]) for k, v in by_repo.items()}
        build_enrich_queue(new_infos, tweets_by_repo, ai_cache)

    # 作者信息（按 handle 缓存；网页来源不需要调 X 命令）
    handles: dict[str, str] = {}   # tweet id -> handle
    for key, tws in by_repo.items():
        for tw in tws:
            if not tw.get("source"):
                handles[tw["id"]] = ""
    if handles:
        log(f"补作者信息（{len(handles)} 条推文）")
        for tw_id in handles:
            tw = tweets[tw_id]
            u = (tw.get("user") or {})
            hint = u.get("screenName") or u.get("username") or ""
            if not hint:
                key = str(u.get("restId") or u.get("id") or "")
                cached = user_cache.get(key)
                if isinstance(cached, dict) and cached.get("handle"):
                    hint = cached["handle"]
            author = fetch_user(tw_id, hint, user_cache)
            if author.get("handle"):
                key = str(u.get("restId") or u.get("id") or author["handle"])
                user_cache[key] = author
            handles[tw_id] = author.get("handle") or ""
            tweets[tw_id]["_author"] = author
        write_json(CACHE / "users.json", user_cache)

    # 图片本地化（og 图 / 头像），失败的仍用远程地址
    avatar_local: dict[str, str] = {}
    for tw in tweets.values():
        author = tw.get("_author") or {}
        handle = author.get("handle") or ""
        if not handle or handle in avatar_local:
            continue
        avatar_local[handle] = local_image(author.get("avatar") or "",
                                           f"avatar-{safe_name(handle)}.jpg")

    # 组装条目
    items = []
    now = datetime.now(timezone.utc)
    for key, tws in by_repo.items():
        info = infos.get(key)
        if not info:
            continue
        tws.sort(key=lambda t: (-t["_sort"], -t.get("likes", 0)))
        ai = ai_cache.get(key) or {}
        tweets_out = []
        seen_handles = []
        for tw in tws:
            if tw.get("source"):
                tweets_out.append({k: tw[k] for k in ("id", "url", "source", "at")})
                continue
            author = tweets[tw["id"]].get("_author") or {}
            handle = author.get("handle") or ""
            if handle and handle not in seen_handles:
                seen_handles.append(handle)
            tweets_out.append({
                "id": tw["id"],
                "url": f"https://x.com/{handle or 'i'}/status/{tw['id']}",
                "handle": handle,
                "name": author.get("name") or "",
                "avatar": avatar_local.get(handle) or author.get("avatar") or "",
                "text": tw["text"],
                "likes": tw["likes"],
                "at": tw["at"],
            })
        latest = tws[0]["_sort"]
        items.append({
            "repo": info["repo"],
            "url": info["url"],
            "owner": info["repo"].split("/")[0],
            "name": info["repo"].split("/")[-1],
            "stars": info["stars"],
            "language": info["language"],
            "gh_desc": info["gh_desc"],
            "pushed_at": info.get("pushed_at") or "",
            # 列表缩略图：方形仓库主头像；None = 默认 identicon，前端画字母方块
            "icon": repo_thumb(info["repo"]),
            "summary": ai.get("summary") or fallback_summary(info, tweets_out),
            "points": ai.get("points") or [],
            "category": ai.get("category") or guess_category(info),
            "latest_at": iso(datetime.fromtimestamp(latest, timezone.utc)) if latest else "",
            "tweet_count": len(tweets_out),
            "recommenders": seen_handles,
            "tweets": tweets_out[:6],
        })
    items.sort(key=lambda it: (it["latest_at"], it["stars"]), reverse=True)

    # ---------------------------------------------------------------- 累加合并
    # 和上一版 data.json 按仓库合并：推文并集去重、星数等仓库字段用新的；
    # 只有旧版才有的仓库整条保留；合并后超过 60 天没新推荐的丢掉。
    if isinstance(prev.get("items"), list):
        by_key = {it["repo"].lower(): it for it in items if it.get("repo")}
        for old in prev["items"]:
            if not isinstance(old, dict) or not old.get("repo"):
                continue
            key = old["repo"].lower()
            key = aliases.get(key, key)
            cur = by_key.get(key)
            if cur:
                seen = {t["id"] for t in cur["tweets"]}
                merged = sorted(
                    cur["tweets"] + [t for t in old.get("tweets") or [] if t.get("id") not in seen],
                    key=lambda t: (t.get("at") or "", t.get("likes") or 0), reverse=True)
                ats = [t.get("at") or "" for t in merged]
                if ats:
                    cur["latest_at"] = max(ats)
                cur["tweets"] = merged[:6]
                cur["tweet_count"] = len(merged)
                recs: list[str] = []
                for t in cur["tweets"]:
                    h = t.get("handle") or ""
                    if h and h not in recs:
                        recs.append(h)
                cur["recommenders"] = recs or cur["recommenders"]
            else:
                by_key[key] = old
        items = list(by_key.values())
        items.sort(key=lambda it: (it.get("latest_at") or "", it.get("stars") or 0), reverse=True)

    cutoff = iso(now - timedelta(days=60))
    before_drop = len(items)
    items = [it for it in items if (it.get("latest_at") or "") >= cutoff]
    if len(items) != before_drop:
        log(f"丢弃 {before_drop - len(items)} 个超过 60 天没新推荐的项目")

    payload = {
        "updated_at": iso(now),
        "settings_snapshot": {
            "min_faves": min_faves,
            "language": lang,
            "bloggers": [b.get("handle") for b in settings.get("bloggers") or [] if b.get("enabled", True)],
        },
        "partial": bool(failures),
        "partial_sources": failures,
        "count": len(items),
        "items": items,
    }
    write_json(OUT, payload)
    log(f"写出 {OUT}：{len(items)} 个项目，{sum(it['tweet_count'] for it in items)} 条推荐，"
        f"用时 {time.monotonic() - started:.1f}s")
    return 0


if __name__ == "__main__":
    if sys.argv[1:]:   # 别让 --help 也真抓一轮
        raise SystemExit("用法：python3 fetch.py（不带参数，马上抓一轮；设置写在 .env 和 config.json）")
    rc = main()
    sys.exit(rc)
