#!/usr/bin/env python3
"""GitHub 雷达 · 本地服务。

静态出 public/，外加这些 API（只读三个给助手用，POST 两个给页面用）：
  GET  /api/state             → 收藏 + 设置（data/state.json）
  GET  /api/repos             → 全部项目，?q= 搜名字/描述/摘要，?fav=想试|已试过 过滤，
                                ?sort=latest|stars|likes|recommenders 排序，
                                ?min_likes=N 只留点赞够 N 或有订阅博主推荐的（不传不过滤）
  GET  /api/repos/<o>/<r>     → 单个项目（含推文 + 收藏状态/备注）
  GET  /api/refresh           → {running, last_updated, failed}：现在有没有一轮抓取在跑
  GET  /api/index             → 页面首屏用的精简索引：列表要的字段 + 每条推文只留 handle/likes，
                                全量约 1/14（data.json 的 tweets 正文/要点不带）；带 ETag，304 不重传。
                                推文正文、要点打开详情时再走 /api/repos/<o>/<r>
  POST /api/state             → 合并保存（favorites 整块替换，settings 按节合并）
  POST /api/blogger           → 添加博主（X 来源开着时顺手补名字/头像）
  POST /api/refresh           → 后台起一轮 fetch.py；已有一轮在跑就只回 running
  POST /api/resolve           → 手动收藏第一步：打字或截图 → 候选项目（截图用 AI_VISION_MODEL 认字）
  POST /api/favorite-repo     → 手动收藏第二步：确认候选 → 用 GitHub API 补 stars/描述/语言，
                                写进 state.json 的 manual_repos + favorites
只绑 127.0.0.1:8791。`python3 server.py --demo` 用编造的示例数据起服务，不用登录也不用 AI 接口。
"""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from functools import partial
import gzip
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import radar_config

HERE = Path(__file__).resolve().parent
PUBLIC = HERE / "public"
DATA_JSON = Path(os.environ.get("GH_RADAR_DATA_JSON") or (PUBLIC / "data.json"))  # 自测可指到副本
DEALS_JSON = Path(os.environ.get("GH_RADAR_DEALS_JSON") or (PUBLIC / "deals.json"))  # 羊毛雷达数据
DATA = Path(os.environ.get("GH_RADAR_DATA") or (HERE / "data"))  # 自测可指到副本目录
STATE = DATA / "state.json"
CONFIG = radar_config.CONFIG_FILE
LOGS = HERE / "logs"
# 抓取锁：fetch.py 开跑时写、收尾（含异常）删；只存一个 pid/开始时间
FETCH_LOCK = DATA / "fetch.lock"
FETCH_STALE_SEC = 45 * 60   # 被 kill -9 留下的僵尸锁，超过这个时长当成没在跑
PYTHON = os.environ.get("GH_RADAR_PY") or sys.executable

HOST = "127.0.0.1"
try:
    PORT = int(os.environ.get("GH_RADAR_PORT") or 8791)  # 自测时 GH_RADAR_PORT=8792 起一份副本
except ValueError:
    raise SystemExit("GH_RADAR_PORT 要写数字，比如 9000。检查 .env 或你刚敲的命令") from None

# 手动收藏：仓库元数据走本机 gh CLI（已登录用户账号，5000/h 够用）
GH = os.environ.get("GH_RADAR_GH") or "gh"
# 截图认字：默认用仓库里的 aux_ai.py（.env 的 AI_VISION_MODEL）；路径/消费者 id 都可覆盖
AUX_AI_DIR = Path(os.environ.get("GH_RADAR_AUX_AI_DIR") or HERE)
AUX_AI_CONSUMER = os.environ.get("AUX_AI_CONSUMER") or "repo-deal-radar"
# 截图接口：只收这几类图
IMAGE_MIME = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp")
MAX_IMAGE_BYTES = 8 * 1024 * 1024

# ?sort= 允许的取值，默认按最新
SORTS = ("latest", "stars", "likes", "recommenders")
DEAL_SORTS = ("latest", "recommenders", "deadline", "sources")

# ?fav= 的中文值 → state.json 里的 status
FAV_MAP = {"想试": "want", "已试过": "tried", "want": "want", "tried": "tried"}

REPO_PATH_RE = re.compile(r"^/api/repos/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,100})/?$")
DEAL_PATH_RE = re.compile(r"^/api/deals/([A-Za-z0-9_.-]{1,64})/?$")
# 从一段话/截图文字里认仓库：GitHub 链接、owner/repo、@owner/repo
GITHUB_URL_RE = re.compile(
    r"github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,100})", re.I)
REPO_SLUG_RE = re.compile(r"(?<![\w.-])([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,100})(?![\w.-])")
OCR_PROMPT = (
    "这是一张手机截图。请只提取图里的文字，逐行原样输出，不要解释。"
    "特别注意 GitHub 仓库名（形如 owner/repo）、项目名、用户名、网址。"
)
# 截图里到处都是的 GitHub 界面词：当项目名去搜只会搜出垃圾，直接当噪音滤掉
GITHUB_NOISE = {
    "code", "issues", "issue", "pull", "pulls", "request", "requests", "more", "public",
    "private", "about", "readme", "license", "licence", "releases", "release", "activity",
    "notifications", "fork", "forks", "star", "stars", "watch", "main", "master", "branch",
    "branches", "commit", "commits", "contributors", "settings", "insights", "actions",
    "projects", "wiki", "security", "packages", "sponsor", "follow", "following", "followers",
    "github", "http", "https", "www", "com", "html", "raw", "blob", "tree",
    "the", "and", "for", "with", "from", "this", "that", "you", "app", "apps",
}

DEFAULT_SETTINGS = {
    "min_faves": 0,
    "language": "zh",
    "bloggers": [],
    "discord_push": False,
    "auto_update": True,
}

_lock = threading.Lock()
DEMO = False   # --demo：只看示例数据，不起抓取

# 手动抓取：_refresh_proc 是本进程起的那一轮；锁文件还兜住 launchd 定时那一轮
_refresh_guard = threading.Lock()
_refresh_proc = None


# ---------------------------------------------------------------- data.json 内存缓存
_data_cache: dict = {"key": None, "data": None, "index": None, "index_raw": None, "index_gz": None}
_data_lock = threading.RLock()   # 可重入：索引要在 data.json 版本锁里现算
_deals_cache: dict = {"key": None, "data": None, "index": None, "index_raw": None, "index_gz": None, "etag": None}


def load_deals() -> dict:
    """deals.json 解析一次放内存，文件被原子替换后自动失效。"""
    with _data_lock:
        try:
            st = DEALS_JSON.stat()
            key = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if _deals_cache["key"] == key:
            return _deals_cache["data"] or {}
        data = read_json(DEALS_JSON, {}) if key is not None else {}
        if not isinstance(data, dict):
            data = {}
        _deals_cache.update(key=key, data=data, index=None, index_raw=None, index_gz=None, etag=None)
        return data


def deal_rec_count(it: dict) -> int:
    """一条优惠的推荐人数：优先 recommender_count，兼容老数据/单测回退 recommenders 或 tweet_count。"""
    try:
        rc = int(it.get("recommender_count") or 0)
    except (TypeError, ValueError):
        rc = 0
    if rc > 0:
        return rc
    recs = it.get("recommenders")
    if isinstance(recs, list) and recs:
        return len(recs)
    try:
        tc = int(it.get("tweet_count") or 0)
    except (TypeError, ValueError):
        tc = 0
    srcs = it.get("sources")
    return max(tc, len(srcs) if isinstance(srcs, list) else 0)


def sort_deals(items: list, sort: str = "latest") -> list:
    """羊毛列表稳定排序：过期始终沉底；活跃项按 latest / recommenders / deadline / sources 排。"""
    out = sorted(items, key=lambda it: str(it.get("id") or ""))
    out.sort(key=deal_rec_count, reverse=True)
    out.sort(key=lambda it: str(it.get("latest_at") or ""), reverse=True)
    if sort == "recommenders":
        out.sort(key=lambda it: int(it.get("tweet_count") or 0), reverse=True)
        out.sort(key=deal_rec_count, reverse=True)
    elif sort == "deadline":
        out.sort(key=lambda it: str(it.get("deadline") or it.get("expires_at") or "9999-99-99"))
    elif sort == "sources":
        out.sort(key=lambda it: int(it.get("tweet_count") or 0), reverse=True)
    active = [it for it in out if it.get("status") != "expired"]
    expired = sorted(
        [it for it in out if it.get("status") == "expired"],
        key=lambda it: str(it.get("expired_at") or it.get("expires_at") or it.get("latest_at") or ""),
        reverse=True,
    )
    return active + expired


def _deal_avatars_and_first(it: dict) -> tuple[list[str], str]:
    sources = [s for s in (it.get("sources") or []) if isinstance(s, dict)]
    ranked = sorted(
        sources,
        key=lambda s: (1 if s.get("claim") == "received" else 0, int(s.get("likes") or 0)),
        reverse=True,
    )
    avatars: list[str] = []
    for s in ranked:
        av = str(s.get("avatar") or "").strip()
        if av and av not in avatars:
            avatars.append(av)
            if len(avatars) >= 3:
                break
    first = ""
    recs = [r for r in (it.get("recommenders") or []) if isinstance(r, dict)]
    for pool in (ranked, recs):
        for r in pool:
            h = str(r.get("handle") or "").strip().lstrip("@")
            if h:
                first = "@" + h
                break
        if first:
            break
    if not first:
        for pool in (recs, ranked):
            for r in pool:
                lbl = str(r.get("name") or r.get("platform") or "").strip()
                if lbl:
                    first = lbl
                    break
            if first:
                break
    return avatars, first


def build_deals_index(data: dict) -> list:
    """羊毛雷达精简索引：列表/筛选/搜索需要的字段，不含步骤/坑/完整原话，打开详情再按需拉取。
    [id, product, plan, offer, code, type, link_kind, status, status_label,
     deadline, expired_at, latest_at, recommender_count, tweet_count, avatars, rec_first, campaign, logo]"""
    rows = []
    for it in data.get("items") or []:
        if not isinstance(it, dict) or not it.get("id"):
            continue
        sources = [s for s in (it.get("sources") or []) if isinstance(s, dict)]
        avatars, rec_first = _deal_avatars_and_first(it)
        rows.append([
            str(it["id"]),
            str(it.get("product") or ""),
            str(it.get("plan") or ""),
            str(it.get("offer") or ""),
            str(it.get("code") or ""),
            str(it.get("type") or ""),
            str(it.get("link_kind") or ""),
            str(it.get("status") or ""),
            str(it.get("status_label") or ""),
            str(it.get("deadline") or it.get("expires_at") or ""),
            str(it.get("expired_at") or ""),
            str(it.get("latest_at") or ""),
            deal_rec_count(it),
            max(int(it.get("tweet_count") or 0), len(sources)),
            avatars,
            rec_first,
            str(it.get("campaign") or ""),
            str(it.get("logo") or ""),
        ])
    return rows


def deals_index_payload() -> dict:
    """{v, updated_at, count, partial, partial_sources, id_aliases, items}，按 deals.json 版本缓存。"""
    with _data_lock:
        data = load_deals()
        rows = _deals_cache["index"]
        if rows is None:
            rows = _deals_cache["index"] = build_deals_index(data)
    aliases = data.get("id_aliases") if isinstance(data.get("id_aliases"), dict) else {}
    return {
        "v": 1,
        "updated_at": data.get("updated_at"),
        "count": data.get("count", len(rows)),
        "partial": bool(data.get("partial")),
        "partial_sources": data.get("partial_sources") or [],
        "id_aliases": aliases,
        "utc_offset": str(data.get("utc_offset") or ""),
        "items": rows,
    }


def deals_index_wire() -> tuple[bytes, bytes, str]:
    """(原样, gzip, etag)，一版 deals.json 只算一次。"""
    with _data_lock:
        load_deals()
        if _deals_cache["index_raw"] is not None:
            return _deals_cache["index_raw"], _deals_cache["index_gz"], _deals_cache["etag"]
        raw = json.dumps(deals_index_payload(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(raw, 6)
        etag = 'W/"' + hashlib.md5(raw).hexdigest()[:24] + '"'
        _deals_cache.update(index_raw=raw, index_gz=gz, etag=etag)
        return raw, gz, etag


def load_data() -> dict:
    """data.json 解析一次放内存（7.5M，每次请求现解析要上百毫秒）；文件被原子替换后自动失效。"""
    with _data_lock:
        try:
            st = DATA_JSON.stat()
            key = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if _data_cache["key"] == key:
            return _data_cache["data"] or {}
        data = read_json(DATA_JSON, {}) if key is not None else {}
        if not isinstance(data, dict):
            data = {}
        _data_cache.update(key=key, data=data, index=None, index_raw=None, index_gz=None)
        return data


def build_index(data: dict) -> list:
    """精简索引：每个项目一个数组，比对象省一半。
    [repo, stars, language, summary, icon, category, latest_at, 推文 handle 列表, 推文点赞列表, 首个推荐人头像]
    url/owner/name 页面从 repo 推；recommenders 页面按 handle 去重还原（和 data.json 里一致）。"""
    rows = []
    for it in data.get("items") or []:
        if not isinstance(it, dict) or not it.get("repo"):
            continue
        tweets = [t for t in (it.get("tweets") or []) if isinstance(t, dict)]
        handles = [str(t.get("handle") or "") for t in tweets]
        first = (it.get("recommenders") or [""])[0]
        avatar = next((t.get("avatar") for t in tweets if t.get("handle") == first), None) \
            or (tweets[0].get("avatar") if tweets else "") or ""
        rows.append([
            str(it["repo"]), int(it.get("stars") or 0), it.get("language") or "",
            it.get("summary") or "", it.get("icon"), it.get("category") or "",
            str(it.get("latest_at") or ""), handles, [t.get("likes") for t in tweets], avatar,
        ])
        if any(t.get("source") for t in tweets):
            rows[-1].append([[t["source"], t["url"]] if t.get("source") else None for t in tweets])
    return rows


def index_payload() -> dict:
    """{items: [...精简行...], updated_at, count, partial, partial_sources}，按 data.json 版本缓存。"""
    with _data_lock:
        data = load_data()
        rows = _data_cache["index"]
        if rows is None:
            rows = _data_cache["index"] = build_index(data)
    return {"v": 1, "updated_at": data.get("updated_at"), "count": data.get("count", len(rows)),
            "partial": bool(data.get("partial")), "partial_sources": data.get("partial_sources") or [],
            "items": rows}


def index_wire() -> tuple[bytes, bytes, str]:
    """(原样, gzip, etag)，一版 data.json 只算一次。整个过程持锁：
    松开再写回去的话，中间 data.json 换版会把旧版索引记到新版名下。"""
    with _data_lock:
        load_data()          # 先对一下 data.json 有没有换版（换了会把下面的缓存清掉），再看缓存
        if _data_cache["index_raw"] is not None:
            return _data_cache["index_raw"], _data_cache["index_gz"], _data_cache["etag"]
        raw = json.dumps(index_payload(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(raw, 6)
        etag = 'W/"' + hashlib.md5(raw).hexdigest()[:24] + '"'
        _data_cache.update(index_raw=raw, index_gz=gz, etag=etag)
        return raw, gz, etag


def max_likes(it: dict) -> int:
    likes = [int(t.get("likes") or 0) for t in (it.get("tweets") or []) if isinstance(t, dict)]
    return max(likes) if likes else 0


def sort_items(items: list, sort: str) -> list:
    """稳定排序：主键降序，并列时按最新、再按仓库名，和前端保持同一口径。"""
    out = sorted(items, key=lambda it: str(it.get("repo") or ""))
    out.sort(key=lambda it: str(it.get("latest_at") or ""), reverse=True)
    if sort == "stars":
        out.sort(key=lambda it: int(it.get("stars") or 0), reverse=True)
    elif sort == "likes":
        out.sort(key=max_likes, reverse=True)
    elif sort == "recommenders":
        out.sort(key=lambda it: len(it.get("recommenders") or []), reverse=True)
    return out


def followed_handles(state: dict) -> set[str]:
    """设置里开着的博主（小写），用于「博主推荐的优先显示」放行。"""
    rows = ((state.get("settings") or {}).get("bloggers") or [])
    out = set()
    for b in rows:
        if not isinstance(b, dict) or not b.get("enabled", True):
            continue
        handle = str(b.get("handle") or "").lstrip("@").strip().lower()
        if handle:
            out.add(handle)
    return out


def passes_min_likes(it: dict, min_likes: int, handles: set[str]) -> bool:
    """最高赞达标、或订阅博主推荐过放行；网页来源无 X 赞数，改按仓库星数 >= min_likes；min_likes=0 全放行。"""
    if min_likes <= 0:
        return True
    if max_likes(it) >= min_likes:
        return True
    stars = int(it.get("stars") or 0)
    for t in it.get("tweets") or []:
        if not isinstance(t, dict):
            continue
        if str(t.get("handle") or "").lower() in handles:
            return True
        if t.get("source") and stars >= min_likes:
            return True
    return False


# ---------------------------------------------------------------- 手动收藏的 GitHub 侧

class GhError(RuntimeError):
    """gh CLI 调用失败（没登录 / 查不到 / 网络）。消息给页面直接显示。"""


class ImageError(RuntimeError):
    """截图认字失败（图太大/格式不认/看图的 AI 没答上）。"""


class GhSetupError(GhError):
    """没装 gh 或没登录：换个词再搜也没用，得先去装好。"""


def gh_api(path: str, timeout: int = 30):
    """`gh api <path>` → dict/list。失败抛 GhError（消息里带 gh 的 stderr 摘要，不含 token）。"""
    try:
        proc = subprocess.run([GH, "api", path], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as err:
        raise GhSetupError("这台电脑没装 GitHub CLI（gh）。到 https://cli.github.com 装好，"
                           "在终端运行 gh auth login 登录，再回来查一次") from err
    except subprocess.TimeoutExpired as err:
        raise GhError("GitHub 接口超时，再试一次") from err
    if proc.returncode != 0:
        if proc.returncode == 4 or "gh auth login" in (proc.stderr or "") or "HTTP 401" in (proc.stderr or ""):
            raise GhSetupError("GitHub CLI（gh）还没登录，或登录过期了。在终端运行 gh auth login 登录，再回来查一次")
        msg = (proc.stderr or "").strip().splitlines()
        reason = msg[-1] if msg else "gh api 失败了"
        raise GhError(reason[:200])
    try:
        return json.loads(proc.stdout or "null")
    except ValueError as err:
        raise GhError("GitHub 返回了看不懂的内容") from err


def repo_item(d: dict) -> dict:
    """GitHub API 的仓库对象 → 页面认的那套 item 形状（手动收藏用，没有推文）。"""
    full = str(d.get("full_name") or "")
    owner = d.get("owner") or {}
    desc = str(d.get("description") or "").strip()
    return {
        "repo": full,
        "name": full.split("/")[-1] if full else "",
        "owner": str(owner.get("login") or (full.split("/")[0] if full else "")),
        "stars": int(d.get("stargazers_count") or 0),
        "language": d.get("language") or "",
        "gh_desc": desc,
        "summary": desc or "（这个仓库没写一句话介绍）",
        "icon": str(owner.get("avatar_url") or "") or None,
        "url": str(d.get("html_url") or ("https://github.com/" + full if full else "")),
        "pushed_at": d.get("pushed_at") or "",
        "topics": [str(t) for t in (d.get("topics") or [])][:8],
        "source": "manual",
    }


def parse_repo_refs(text: str) -> list:
    """从一段字里抽 owner/repo（去重保序）。GitHub 链接优先，其余按出现顺序。"""
    text = str(text or "")
    out, seen = [], set()

    def add(owner: str, repo: str) -> None:
        repo = repo.rstrip(".")
        if repo.lower().endswith(".git"):
            repo = repo[:-4]
        key = f"{owner}/{repo}".lower()
        if not owner or len(repo) < 2 or key in seen:
            return
        if owner.lower() in GITHUB_NOISE or repo.lower() in GITHUB_NOISE:
            return
        if owner.lower() in ("http", "https", "www", "com", "data"):
            return
        seen.add(key)
        out.append((owner, repo))

    for m in GITHUB_URL_RE.finditer(text):
        add(m.group(1), m.group(2))
    for m in REPO_SLUG_RE.finditer(text):
        add(m.group(1), m.group(2))
    return out


_meta_cache: dict = {}       # full_name(lower) → (at, item)
_meta_lock = threading.Lock()
META_TTL = 600               # 10 分钟：同一个项目反复查不重复打 GitHub


def repo_meta(full_name: str, refresh: bool = False) -> dict:
    """查一个仓库的 stars/描述/语言（带 10 分钟缓存）。查不到抛 GhError。"""
    key = full_name.lower()
    if not refresh:
        with _meta_lock:
            hit = _meta_cache.get(key)
        if hit and time.time() - hit[0] < META_TTL:
            return hit[1]
    data = gh_api("repos/" + full_name)
    if not isinstance(data, dict) or not data.get("full_name"):
        raise GhError(f"GitHub 上没找到 {full_name}")
    item = repo_item(data)
    with _meta_lock:
        _meta_cache[key] = (time.time(), item)
    return item


def github_search(query: str, limit: int = 3) -> list:
    """按名字搜仓库（按 best match），返回前 limit 个 item。搜不到回空列表。"""
    query = str(query or "").strip()
    if not query:
        return []
    from urllib.parse import quote
    data = gh_api(f"search/repositories?q={quote(query)}&per_page={max(1, limit)}")
    rows = data.get("items") if isinstance(data, dict) else None
    return [repo_item(d) for d in (rows or []) if isinstance(d, dict)][:limit]


def image_data_url(payload: dict) -> str:
    """页面给的是 data URL 或裸 base64，都归一成 data URL。"""
    raw = str(payload.get("image") or payload.get("image_b64") or "").strip()
    if not raw:
        raise ImageError("没有收到图片")
    mime = str(payload.get("mime") or "image/png").strip().lower()
    if raw.startswith("data:"):
        head, _, body = raw.partition(",")
        m = re.match(r"data:([^;]+)", head or "")
        if m:
            mime = m.group(1).lower()
        raw = body
    if mime not in IMAGE_MIME:
        raise ImageError(f"不认这种图（{mime}），用 PNG / JPEG 截图")
    try:
        blob = base64.b64decode(raw, validate=False)
    except (ValueError, TypeError) as err:
        raise ImageError("图片数据坏了，重选一张") from err
    if not blob:
        raise ImageError("图片是空的")
    if len(blob) > MAX_IMAGE_BYTES:
        raise ImageError("图太大了（超过 8MB），裁一下再传")
    return f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}"


def ocr_image(data_url: str, timeout: int = 150) -> str:
    """截图 → 字。看图的型号没配或没答上，抛 ImageError。"""
    if str(AUX_AI_DIR) not in sys.path:
        sys.path.insert(0, str(AUX_AI_DIR))
    try:
        import aux_ai
    except Exception as err:  # noqa: BLE001 —— 没装/路径不对都算认不了字
        raise ImageError(f"看图的 AI 没接上（{type(err).__name__}）") from err
    messages = [{"role": "user", "content": [
        {"type": "text", "text": OCR_PROMPT},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]}]
    try:
        res = aux_ai.chat(AUX_AI_CONSUMER, "vision", messages, timeout=timeout, max_tokens=1200)
    except Exception as err:  # noqa: BLE001 —— AuxAIError 及各种底层异常都算认不出
        raise ImageError(str(err)[:200] or "看图的 AI 没答上") from err
    return str(res.get("text") or "").strip()


def resolve_candidates(words: str, limit: int = 3) -> dict:
    """一段字 → 候选项目。先认 owner/repo（GitHub 直查），认不出再按名字搜。"""
    words = str(words or "").strip()
    out, seen, notes = [], set(), []

    def add(item: dict) -> None:
        key = str(item.get("repo") or "").lower()
        if not key or key in seen:
            return
        seen.add(key)
        out.append(item)

    for owner, repo in parse_repo_refs(words)[:limit]:
        try:
            add(repo_meta(f"{owner}/{repo}"))
        except GhSetupError:
            raise
        except GhError as err:
            notes.append(f"{owner}/{repo}：{err}")
    if len(out) < limit:
        for q in search_terms(words):
            try:
                for item in github_search(q, limit):
                    if len(out) >= limit:
                        break
                    if not name_matches(item, q):   # 名字/描述都对不上 = 搜出来的噪音
                        continue
                    add(item)
            except GhSetupError:
                raise
            except GhError as err:
                notes.append(str(err))
            if len(out) >= limit:
                break
    return {"candidates": out, "notes": notes}


def name_matches(item: dict, term: str) -> bool:
    """搜索结果得真的跟这个词有关系（仓库名或描述里有），否则不要。"""
    hay = f"{item.get('repo') or ''} {item.get('gh_desc') or ''}".lower()
    term = str(term or "").strip().lower()
    if not term:
        return False
    if term in hay:
        return True
    pieces = [p for p in re.split(r"[^\w.+-]+", term) if len(p) >= 3]
    return any(p in hay for p in pieces)


def search_terms(words: str) -> list:
    """抽搜关键词：只挑像项目名的词（有数字/大小写混排优先，其次够长的），滤掉 GitHub 界面词。"""
    words = str(words or "")
    strong, weak, seen = [], [], set()

    def push(bucket: list, term: str) -> None:
        term = term.strip().strip("@#()[]{}\"'`").strip()
        term = term.rstrip(".,;:。，；：")
        low = term.lower()
        if not (2 <= len(term) <= 60) or low in seen or low in GITHUB_NOISE:
            return
        if low.startswith("http") or not re.search(r"[A-Za-z]", term):
            return
        if "/" in term and parse_repo_refs(term):
            return    # owner/repo 那一路已经直查过了
        seen.add(low)
        bucket.append(term)

    for line in words.splitlines():
        for tok in re.split(r"[\s,，、。;；:：/\n]+", line.strip()):
            tok = tok.strip()
            if len(tok) < 3 or tok.lower() in GITHUB_NOISE:
                continue
            if not re.search(r"[A-Za-z]", tok):
                continue
            if re.search(r"\d", tok) or re.search(r"[a-z][A-Z]", tok):
                push(strong, tok)
            elif len(tok) >= 5:
                push(weak, tok)
    return (strong + weak)[:3]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def default_deal_settings() -> dict:
    return {"show_expired": True, "products": {}, "bloggers": []}


def blank_state() -> dict:
    """首次启动：用 config.json 的出厂设置铺一份 state。"""
    cfg = read_json(CONFIG, {}) or {}
    settings = dict(DEFAULT_SETTINGS)
    for key in ("min_faves", "language", "discord_push", "auto_update"):
        if key in cfg:
            settings[key] = cfg[key]
    if isinstance(cfg.get("bloggers"), list) and cfg["bloggers"]:
        settings["bloggers"] = [
            {"handle": str(b.get("handle") or "").lstrip("@"), "enabled": bool(b.get("enabled", True)),
             "name": b.get("name") or "", "avatar": b.get("avatar") or ""}
            for b in cfg["bloggers"] if str(b.get("handle") or "").strip()
        ]
    settings["deals"] = default_deal_settings()
    if isinstance(cfg.get("deals"), dict):
        src = cfg["deals"]
        if isinstance(src.get("show_expired"), bool):
            settings["deals"]["show_expired"] = src["show_expired"]
    return {"favorites": {}, "settings": settings, "updated_at": now_iso()}


def load_state() -> dict:
    state = read_json(STATE, None)
    if not isinstance(state, dict):
        state = blank_state()
        write_json_atomic(STATE, state)
    state.setdefault("favorites", {})
    state.setdefault("manual_repos", {})   # 手动收藏的项目：不在推文数据里也留一份元数据
    settings = state.setdefault("settings", dict(DEFAULT_SETTINGS))
    for key, val in DEFAULT_SETTINGS.items():
        settings.setdefault(key, val)
    deals = settings.setdefault("deals", default_deal_settings())
    if not isinstance(deals, dict):
        deals = settings["deals"] = default_deal_settings()
    deals.setdefault("show_expired", True)
    deals.setdefault("products", {})
    deals.setdefault("bloggers", [])
    follow_deal_aliases(state["favorites"])
    return state


def follow_deal_aliases(faves: dict) -> None:
    """两条优惠合成一条后，按旧编号存的收藏跟到合并后的那条；两边都收藏过就留后收藏的。"""
    aliases = load_deals().get("id_aliases")
    for old, new in (aliases.items() if isinstance(aliases, dict) else ()):
        src, dst = f"deal:{old}", f"deal:{new}"
        if src not in faves:
            continue
        fav, cur = faves.pop(src), faves.get(dst)
        if not isinstance(cur, dict) or str((fav or {}).get("at") or "") > str(cur.get("at") or ""):
            faves[dst] = fav


def manual_items(state: dict) -> list:
    """state.manual_repos → 页面 item 列表（补上 latest_at=收藏时间，好和推文项目一起排）。"""
    rows = state.get("manual_repos") if isinstance(state.get("manual_repos"), dict) else {}
    out = []
    for repo, rec in rows.items():
        if not isinstance(rec, dict):
            continue
        item = dict(rec)
        item.setdefault("repo", repo)
        item.setdefault("summary", item.get("gh_desc") or "（手动收藏）")
        item["manual"] = True
        item.setdefault("tweets", [])
        item.setdefault("recommenders", [])
        item.setdefault("points", [])
        item["latest_at"] = rec.get("at") or ""
        out.append(item)
    return out


def lookup_user(handle: str) -> dict:
    """用 X 命令行工具的 `user <handle>` 补头像/名字；X 来源没开或查不到就返回空字段（不拦着添加）。"""
    handle = handle.lstrip("@").strip()
    out = {"handle": handle, "name": "", "avatar": ""}
    cmd = [str(c) for c in radar_config.get("x.command") or []]
    if not cmd or not radar_config.source_on("x"):
        return out
    try:
        proc = subprocess.run([*cmd, "user", handle, "--format", "json"],
                              capture_output=True, text=True, timeout=45)
        raw = proc.stdout
        start = raw.find("{")
        if proc.returncode == 0 and start >= 0:
            d = json.loads(raw[start:])
            out = {"handle": d.get("screenName") or handle,
                   "name": d.get("name") or "",
                   "avatar": d.get("profileImageUrl") or ""}
    except Exception:  # noqa: BLE001 —— 查不到就只留 handle
        pass
    return out


def lock_age() -> float | None:
    try:
        return time.time() - FETCH_LOCK.stat().st_mtime
    except OSError:
        return None


def fetch_running() -> bool:
    """本进程起的子进程还活着，或 fetch.py 留了新鲜的锁（launchd 那轮）。"""
    global _refresh_proc
    if _refresh_proc is not None and _refresh_proc.poll() is None:
        return True
    age = lock_age()
    return age is not None and age < FETCH_STALE_SEC


def last_updated() -> str | None:
    return load_data().get("updated_at")


def start_refresh() -> dict:
    """起一轮抓取；已经有一轮在跑（含 launchd 定时轮）就直接回 running，不另起。"""
    global _refresh_proc
    if DEMO:
        return {"running": False, "started": False, "last_updated": last_updated()}
    with _refresh_guard:
        if fetch_running():
            return {"running": True, "started": False, "last_updated": last_updated()}
        try:  # 过期的僵尸锁先清掉，不然永远起不来
            FETCH_LOCK.unlink()
        except OSError:
            pass
        LOGS.mkdir(parents=True, exist_ok=True)
        log_path = LOGS / "fetch.log"
        try:
            with open(log_path, "ab") as logf:
                logf.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 页面点了「立即抓取」\n".encode())
                logf.flush()
                try:
                    proc = subprocess.Popen(
                        [PYTHON, str(HERE / "fetch.py")], cwd=str(HERE),
                        stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
                except OSError:  # GH_RADAR_PY 指的解释器不在：退回跑本服务这个
                    proc = subprocess.Popen(
                        [sys.executable, str(HERE / "fetch.py")], cwd=str(HERE),
                        stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as err:
            return {"running": False, "started": False, "error": str(err),
                    "last_updated": last_updated()}
        _refresh_proc = proc
        return {"running": True, "started": True, "last_updated": last_updated()}


class Handler(SimpleHTTPRequestHandler):
    server_version = "repo-deal-radar/1.0"
    # HTTP/1.1：连接可以复用，更要紧的是浏览器只对 1.1 的响应做条件请求 ——
    # 答成 1.0 时 Chrome 压根不带 If-None-Match / If-Modified-Since 回来，
    # ETag 和「页面每次问一句有没有变」都落空，每次都是整份重传
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 日志轻一点
        print("[%s] %s" % (self.log_date_time_string(), fmt % args), flush=True)

    def send_head(self):
        # 页面每次都回来问一下：没有这行，手机按「文件很久没改」把旧页面缓存好几天
        self._page = urlparse(self.path).path.endswith(("/", ".html"))
        return super().send_head()

    def end_headers(self):
        if getattr(self, "_page", False):
            self.send_header("Cache-Control", "no-cache")
            self._page = False
        super().end_headers()

    # -------------------------------------------------------------- helpers
    def _send_json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._write_json(body, code)

    def _write_json(self, body: bytes, code: int = 200, etag: str | None = None,
                    gz: bytes | None = None) -> None:
        """可缓存的 JSON：带 ETag，浏览器下次带着 If-None-Match 来，没变就 304 不重传正文。
        不写 max-age：数据一天更两回，缓存能用，但每次打开得回源问一句有没有变。
        收得住 gzip 就压（gz 传了现成的就用，没传现压）。"""
        validators = ",".join(self.headers.get_all("If-None-Match", []))
        tags = re.findall(r'(?:^|,)\s*(?:W/)?("[^"]*"|\*)\s*(?=,|$)', validators)
        if etag and ("*" in tags or etag.removeprefix("W/") in tags):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        encodings = {}
        for entry in ",".join(self.headers.get_all("Accept-Encoding", [])).lower().split(","):
            name, _, params = entry.partition(";")
            quality = re.search(r'\bq\s*=\s*([0-9.]+)', params)
            try:
                encodings[name.strip()] = float(quality[1]) if quality else 1
            except ValueError:
                continue
        accept = 0 < encodings.get("gzip", encodings.get("*", 0)) <= 1
        gzipped = False
        if accept and gz is not None and len(gz) < len(body):
            body, gzipped = gz, True
        elif accept and len(body) > 600:          # 就几十字节的压了反而更大，不压
            packed = gzip.compress(body, 5)
            if len(packed) < len(body):
                body, gzipped = packed, True
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if etag:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept-Encoding")
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_index(self) -> None:
        raw, gz, etag = index_wire()
        self._write_json(raw, etag=etag, gz=gz)

    def _send_deals_index(self) -> None:
        raw, gz, etag = deals_index_wire()
        self._write_json(raw, etag=etag, gz=gz)

    def _send_cacheable(self, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._write_json(body, etag='W/"' + hashlib.md5(body).hexdigest()[:24] + '"')

    def _read_body(self, limit: int) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:                 # 长度都读不懂：没法知道正文在哪结束，这条连接别再复用
            self.close_connection = True
            return {}
        if length > limit:
            # 丢弃大正文时限制单次读取的内存，同时保留连接。
            remaining = length
            while remaining:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    self.close_connection = True
                    break
                remaining -= len(chunk)
            return {}
        raw = self.rfile.read(length) if length else b""
        if len(raw) != length:
            self.close_connection = True
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    # -------------------------------------------------------------- routes
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if path == "/api/state":
            with _lock:
                self._send_json(load_state())
            return
        if path == "/api/repos":
            self._send_cacheable(self._repos(qs))
            return
        if path == "/api/index":
            self._send_index()
            return
        if path == "/api/index/points":
            self._send_cacheable({
                it["repo"]: " ".join(str(point) for point in it["points"])
                for it in load_data().get("items") or []
                if isinstance(it, dict) and it.get("repo") and it.get("points")
            })
            return
        m = REPO_PATH_RE.match(parsed.path)  # 尾斜杠两种都收
        if m:
            self._send_cacheable(self._repo_detail(m.group(1), m.group(2)))
            return
        if path == "/api/deals":
            self._send_cacheable(self._deals(qs))
            return
        if path == "/api/deals/index":
            self._send_deals_index()
            return
        dm = DEAL_PATH_RE.match(parsed.path)
        if dm:
            self._send_cacheable(self._deal_detail(dm.group(1)))
            return
        if path == "/api/refresh":
            proc = _refresh_proc
            self._send_json({"running": fetch_running(), "last_updated": last_updated(),
                             "failed": bool(proc and proc.poll())})   # 页面上点的那一轮没抓成（原因在日志里）
            return
        if path == "/api/health":
            self._send_json({"ok": True, "at": now_iso()})
            return
        return super().do_GET()

    def _repos(self, qs: dict) -> dict:
        data = load_data()
        items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
        with _lock:
            state = load_state()
        # 只把「收藏着」的手动项目并进来：取消收藏后不该再出现在列表里
        faves = state.get("favorites") or {}
        manual = [m for m in manual_items(state) if str(m.get("repo") or "") in faves]
        known = {str(it.get("repo") or "").lower() for it in items}
        items.extend(m for m in manual if str(m.get("repo") or "").lower() not in known)
        q = (qs.get("q") or [""])[0].strip().lower()
        if q:
            def hit(it: dict) -> bool:
                hay = " ".join([str(it.get(k) or "") for k in
                                ("repo", "gh_desc", "summary", "name", "owner")]).lower()
                return q in hay
            items = [it for it in items if hit(it)]
        fav = (qs.get("fav") or [""])[0].strip()
        status = FAV_MAP.get(fav)
        if status:
            items = [it for it in items
                     if (faves.get(str(it.get("repo") or "") or {}) or {}).get("status") == status]
        min_likes = 0
        raw_min = (qs.get("min_likes") or [""])[0].strip()
        if raw_min:
            try:
                min_likes = max(0, int(raw_min))
            except ValueError:
                min_likes = 0  # 传了看不懂的值就当没传
        if min_likes > 0:
            handles = followed_handles(state)
            items = [it for it in items if passes_min_likes(it, min_likes, handles)]
        sort = (qs.get("sort") or ["latest"])[0].strip()
        if sort not in SORTS:
            sort = "latest"
        items = sort_items(items, sort)
        out = {"count": len(items), "updated_at": data.get("updated_at"), "sort": sort,
               "partial": bool(data.get("partial"))}
        if min_likes > 0:
            out["min_likes"] = min_likes
        if data.get("partial_sources"):
            out["partial_sources"] = data["partial_sources"]
        out["items"] = items
        return out

    def _deals(self, qs: dict) -> dict:
        """羊毛雷达列表：?q= 搜产品/码/说明，?product=、?type= 精准过滤，?fav=want|想试 只看收藏。
        过期项保留在列表里（页面按设置决定显不显示），排序时始终沉底。"""
        payload = load_deals()
        items = [it for it in (payload.get("items") or []) if isinstance(it, dict)]
        q = (qs.get("q") or [""])[0].strip().lower()
        if q:
            def hit_d(it: dict) -> bool:
                hay = " ".join(str(it.get(k) or "") for k in
                               ("product", "code", "offer", "campaign")).lower()
                return q in hay
            items = [it for it in items if hit_d(it)]
        product = (qs.get("product") or [""])[0].strip()
        if product and product != "全部":
            items = [it for it in items if str(it.get("product") or "") == product]
        typ = (qs.get("type") or [""])[0].strip()
        if typ and typ != "全部":
            items = [it for it in items if str(it.get("type") or "") == typ]
        fav = (qs.get("fav") or [""])[0].strip()
        status = FAV_MAP.get(fav)
        if status:
            with _lock:
                faves = load_state().get("favorites") or {}
            def fav_status(it: dict) -> str:
                key = "deal:" + str(it.get("id") or "")
                return str((faves.get(key) or {}).get("status") or "")
            items = [it for it in items if fav_status(it) == status]
        sort = (qs.get("sort") or ["latest"])[0].strip()
        if sort not in DEAL_SORTS:
            sort = "latest"
        items = sort_deals(items, sort)
        return {"count": len(items), "updated_at": payload.get("updated_at"), "sort": sort,
                "partial": bool(payload.get("partial")),
                "partial_sources": payload.get("partial_sources") or [],
                "items": items}

    def _deal_detail(self, deal_id: str) -> dict:
        payload = load_deals()
        aliases = payload.get("id_aliases") if isinstance(payload.get("id_aliases"), dict) else {}
        target = deal_id
        seen = set()
        while target in aliases and target not in seen:
            seen.add(target)
            target = str(aliases[target])
        for it in (payload.get("items") or []):
            if isinstance(it, dict) and str(it.get("id") or "") == target:
                with _lock:
                    fav = (load_state().get("favorites") or {}).get(f"deal:{target}")
                out = dict(it)
                out["favorite"] = fav or {"status": "", "note": ""}
                return out
        return {"error": f"没找到优惠 {deal_id}"}

    def _repo_detail(self, owner: str, repo: str) -> dict:
        data = load_data()
        want = f"{owner}/{repo}".lower()
        for it in (data.get("items") or []):
            if isinstance(it, dict) and str(it.get("repo") or "").lower() == want:
                with _lock:
                    fav = (load_state().get("favorites") or {}).get(str(it["repo"]))
                out = dict(it)
                out["favorite"] = fav or {"status": "", "note": ""}
                return out
        with _lock:  # 手动收藏的（不在推文数据里）也能按仓库名查详情
            state = load_state()
            manual = {str(m.get("repo") or "").lower(): m for m in manual_items(state)}
            favs = state.get("favorites") or {}
        hit = manual.get(want)
        if hit:
            out = dict(hit)
            out["favorite"] = favs.get(str(hit["repo"])) or {"status": "", "note": ""}
            return out
        return {"error": f"没找到 {owner}/{repo}"}

    def do_POST(self):
        path = self.path.split("?")[0]
        # 截图经 base64 放进 JSON，预留 data URL 和其他字段的空间。
        limit = 4 * ((MAX_IMAGE_BYTES + 2) // 3) + 4096 if path == "/api/resolve" else 2_000_000
        payload = self._read_body(limit)
        if path == "/api/state":
            with _lock:
                state = load_state()
                if isinstance(payload.get("favorites"), dict):
                    clean = {}
                    for repo, fav in payload["favorites"].items():
                        if not isinstance(repo, str) or not isinstance(fav, dict):
                            continue
                        status = fav.get("status")
                        if status not in ("want", "tried"):
                            continue
                        clean[repo] = {
                            "status": status,
                            "note": str(fav.get("note") or "")[:500],
                            "at": str(fav.get("at") or now_iso()),
                        }
                    state["favorites"] = clean
                settings = payload.get("settings")
                if isinstance(settings, dict):
                    cur = state["settings"]
                    if "min_faves" in settings:
                        try:
                            cur["min_faves"] = max(0, min(100_000, int(settings["min_faves"])))
                        except (TypeError, ValueError):
                            pass
                    if "language" in settings:
                        lang = str(settings["language"] or "zh")
                        if lang in ("zh", "en", "all"):
                            cur["language"] = lang
                    if "discord_push" in settings:
                        cur["discord_push"] = bool(settings["discord_push"])
                    if "auto_update" in settings:
                        cur["auto_update"] = bool(settings["auto_update"])
                    if isinstance(settings.get("bloggers"), list):
                        rows = []
                        for b in settings["bloggers"]:
                            if not isinstance(b, dict):
                                continue
                            handle = str(b.get("handle") or "").lstrip("@").strip()
                            if not handle:
                                continue
                            rows.append({"handle": handle,
                                         "enabled": bool(b.get("enabled", True)),
                                         "name": str(b.get("name") or ""),
                                         "avatar": str(b.get("avatar") or "")})
                        # 空列表也照收：删到 0 个博主是合法状态
                        cur["bloggers"] = rows
                    deal_src = settings.get("deals")
                    if isinstance(deal_src, dict):
                        cur_deals = cur.get("deals") if isinstance(cur.get("deals"), dict) \
                            else default_deal_settings()
                        if "show_expired" in deal_src:
                            cur_deals["show_expired"] = bool(deal_src["show_expired"])
                        if isinstance(deal_src.get("products"), dict):
                            prods = {}
                            for name, val in list(deal_src["products"].items())[:200]:
                                name = str(name or "").strip()[:60]
                                if name:
                                    prods[name] = bool(val)
                            cur_deals["products"] = prods
                        if isinstance(deal_src.get("bloggers"), list):
                            drows = []
                            for b in deal_src["bloggers"]:
                                if not isinstance(b, dict):
                                    continue
                                handle = str(b.get("handle") or "").lstrip("@").strip()
                                if not handle:
                                    continue
                                drows.append({"handle": handle,
                                              "enabled": bool(b.get("enabled", True)),
                                              "name": str(b.get("name") or ""),
                                              "avatar": str(b.get("avatar") or "")})
                            cur_deals["bloggers"] = drows
                        cur["deals"] = cur_deals
                state["updated_at"] = now_iso()
                write_json_atomic(STATE, state)
                self._send_json(state)
            return

        if path == "/api/refresh":
            self._send_json(start_refresh())
            return

        if path == "/api/resolve":
            query = str(payload.get("text") or "").strip()
            image = payload.get("image") or payload.get("image_b64")
            words = query
            ocr = ""
            if image:
                try:
                    ocr = ocr_image(image_data_url(payload))
                except ImageError as err:
                    self._send_json({"error": str(err), "query": query}, 400)
                    return
                words = (query + "\n" + ocr).strip()
            if not words:
                self._send_json({"error": "先打字或者挑一张截图", "query": query}, 400)
                return
            try:
                found = resolve_candidates(words)
            except GhError as err:
                self._send_json({"error": str(err), "query": query, "ocr": ocr}, 502)
                return
            out = {"query": query, "words": words, "candidates": found["candidates"],
                   "notes": found["notes"][:4]}
            if ocr:
                out["ocr"] = ocr[:1500]
            self._send_json(out)
            return

        if path == "/api/favorite-repo":
            repo = str(payload.get("repo") or "").strip().strip("/")
            if "/" not in repo or len(repo.split("/")) != 2:
                self._send_json({"error": "repo 要写成 owner/repo"}, 400)
                return
            status = payload.get("status") or "want"
            if status not in ("want", "tried"):
                status = "want"
            try:
                item = repo_meta(repo)   # 以 GitHub 上的真名/星数为准（大小写纠回来）
            except GhError as err:
                self._send_json({"error": str(err), "repo": repo}, 502)
                return
            item["at"] = now_iso()
            with _lock:
                state = load_state()
                state.setdefault("manual_repos", {})[item["repo"]] = item
                favorites = state.get("favorites") or {}
                prev = favorites.get(item["repo"]) or {}
                favorites[item["repo"]] = {
                    "status": status,
                    "note": str(payload.get("note") or prev.get("note") or "")[:500],
                    "at": item["at"],
                }
                state["favorites"] = favorites
                state["updated_at"] = now_iso()
                write_json_atomic(STATE, state)
                self._send_json({"ok": True, "item": item, "state": state})
            return

        if path == "/api/blogger":
            handle = str(payload.get("handle") or "").lstrip("@").strip()
            if not handle:
                self._send_json({"error": "缺少 handle"}, 400)
                return
            user = lookup_user(handle)
            with _lock:
                state = load_state()
                rows = [b for b in state["settings"].get("bloggers", [])
                        if str(b.get("handle", "")).lower() != user["handle"].lower()]
                rows.append({"handle": user["handle"], "enabled": True,
                             "name": user["name"], "avatar": user["avatar"]})
                state["settings"]["bloggers"] = rows
                state["updated_at"] = now_iso()
                write_json_atomic(STATE, state)
                self._send_json(state)
            return

        if path == "/api/deal-blogger":
            handle = str(payload.get("handle") or "").lstrip("@").strip()
            if not handle:
                self._send_json({"error": "缺少 handle"}, 400)
                return
            user = lookup_user(handle)
            with _lock:
                state = load_state()
                deals = state["settings"].setdefault("deals", default_deal_settings())
                rows = [b for b in deals.get("bloggers", [])
                        if str(b.get("handle", "")).lower() != user["handle"].lower()]
                rows.append({"handle": user["handle"], "enabled": True,
                             "name": user["name"], "avatar": user["avatar"]})
                deals["bloggers"] = rows
                state["updated_at"] = now_iso()
                write_json_atomic(STATE, state)
                self._send_json(state)
            return

        self._send_json({"error": "not found"}, 404)


def use_demo_data() -> None:
    """把三份数据都指到 data/demo/ 里现写的示例，不碰真数据。收藏和设置也只存在那里。"""
    global DEMO, DATA, STATE, DATA_JSON, DEALS_JSON
    import demo
    DEMO = True
    DATA = HERE / "data" / "demo"
    STATE, DATA_JSON, DEALS_JSON = DATA / "state.json", DATA / "data.json", DATA / "deals.json"
    write_json_atomic(DATA_JSON, demo.repos())
    write_json_atomic(DEALS_JSON, demo.deals())


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):   # 浏览器提前关了连接，不算出错
            super().handle_error(request, client_address)


def port_taken() -> str:
    """端口被占时该怎么办。"""
    other = PORT + 1 if PORT < 65535 else 8792
    return (f"端口 {PORT} 已经有程序在用，多半是上一次开的雷达还没关。\n"
            f"- 是它：回到那个终端按 Ctrl+C 关掉，再运行这条命令\n"
            f"- 不是它，或找不到：换个端口，GH_RADAR_PORT={other} python3 server.py{' --demo' if DEMO else ''}")


def main() -> None:
    args = sys.argv[1:]
    if args not in ([], ["--demo"]):
        raise SystemExit("用法：python3 server.py [--demo]")
    if args:
        use_demo_data()
    load_state()  # 首次启动把 state.json 铺出来
    handler = partial(Handler, directory=str(PUBLIC))
    try:
        httpd = Server((HOST, PORT), handler)
    except OSError as err:
        raise SystemExit(port_taken() if err.errno == errno.EADDRINUSE else f"开不了端口 {PORT}：{err.strerror}。"
                         "换一个，比如 GH_RADAR_PORT=9000") from None
    real_port = httpd.server_address[1]   # GH_RADAR_PORT=0 时是内核分的端口，打出来省得猜
    print(f"GitHub 雷达 http://{HOST}:{real_port}" + ("（示例数据，都是编造的）" if DEMO else ""), flush=True)
    print("用这台电脑的浏览器打开上面的网址；按 Ctrl+C 停止", flush=True)
    if not DEMO and not DATA_JSON.exists() and not DEALS_JSON.exists():
        print("还没有数据：先跑 python3 fetch.py，或者用 python3 server.py --demo 看示例", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
