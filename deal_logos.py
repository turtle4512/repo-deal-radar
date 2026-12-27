"""羊毛雷达的产品 logo：常见 AI 产品用自带图标（brand-logos/，来自 @lobehub/icons，MIT），其余取官网图标。

都压成 128×128 不透明 PNG 放 public/media/，页面直接铺满。拿不到或拿不准是谁家的就不给，页面退回首字母色块。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

import fetch

SIZE = 128
BRAND_DIR = Path(__file__).resolve().parent / "brand-logos"
MISS_FILE = fetch.DATA / "cache" / "deal-logo-miss.json"
RETRY_AFTER = 14 * 86400
FAVICON = "https://t3.gstatic.com/faviconV2?client=SOCIAL&type=FAVICON&fallback_opts=TYPE,SIZE,URL&size=128&url="

# 产品名（小写） → brand-logos/ 里的文件名
BRANDS = {
    "chatgpt": "openai", "openai api": "openai", "openai": "openai", "codex": "codex-color", "sora": "sora-color",
    "claude": "claude-color", "claude code": "claudecode-color",
    "gemini": "gemini-color", "google ai pro": "gemini-color", "google ai plus": "gemini-color",
    "google ai ultra": "gemini-color", "google ai studio": "aistudio", "google ai": "google-color",
    "google cloud": "googlecloud-color", "google colab": "colab-color", "vertex ai": "vertexai-color",
    "antigravity": "antigravity-color", "notebooklm": "notebooklm",
    "github copilot": "githubcopilot", "github": "github", "cursor": "cursor", "windsurf": "windsurf",
    "devin": "devin-color", "kiro": "kiro-color", "qoder": "qoder-color", "trae": "trae-color",
    "opencode": "opencode", "kilo code": "kilocode", "cline": "cline", "roo code": "roocode",
    "command code": "commandcode", "openhands": "openhands-color", "workbuddy": "workbuddy-color",
    "codebuddy": "codebuddy-color", "junie": "junie-color",
    "grok": "grok", "xai": "xai", "perplexity": "perplexity-color", "deepseek": "deepseek-color",
    "kimi": "kimi", "minimax": "minimax-color", "manus": "manus", "mistral": "mistral-color",
    "qwen": "qwen-color", "阿里云": "alibabacloud-color", "阿里云百炼": "bailian-color", "豆包": "doubao-color",
    "火山引擎": "volcengine-color", "coze": "coze", "智谱 glm": "zhipu-color", "zcode": "zai",
    "腾讯云": "tencentcloud-color", "腾讯元宝": "yuanbao-color", "混元": "hunyuan-color",
    "华为云": "huaweicloud-color", "千帆": "baiducloud-color", "文心一言": "wenxin-color",
    "讯飞星火": "spark-color", "七牛云": "qiniu-color", "硅基流动": "siliconcloud-color",
    "小米 mimo": "xiaomimimo", "魔搭社区": "modelscope-color", "stepfun": "stepfun-color",
    "sensenova": "sensenova-color", "openrouter": "openrouter-color", "aihubmix": "aihubmix-color",
    "cometapi": "cometapi-color", "zenmux": "zenmux", "aws": "aws-color", "azure": "azure-color",
    "microsoft": "microsoft-color", "cloudflare": "cloudflare-color", "vercel": "vercel", "v0": "v0",
    "nvidia": "nvidia-color", "nvidia nim": "nvidia-color", "ibm watsonx.ai": "ibm",
    "hugging face": "huggingface-color", "groq": "groq", "together ai": "together-color",
    "fireworks ai": "fireworks-color", "cohere": "cohere-color", "voyage ai": "voyage-color", "jina ai": "jina",
    "nebius": "nebius", "upstage": "upstage-color", "upstage solar": "upstage-color",
    "elevenlabs": "elevenlabs", "suno": "suno", "midjourney": "midjourney", "runway": "runway", "krea": "krea",
    "kling": "kling-color", "capcut": "capcut", "figma": "figma-color", "notion": "notion", "replit": "replit-color",
    "lovable": "lovable-color", "railway": "railway", "zeabur": "zeabur-color", "sakana": "sakana-color",
    "nous portal": "nousresearch", "pollinations": "pollinations", "cerebras inference": "cerebras-color",
    "inception labs": "inception", "deepl": "deepl-color", "adobe": "adobe-color",
    "adobe firefly": "adobefirefly-color", "hailuo ai": "hailuo-color", "anyscale": "anyscale-color",
    "stability ai": "stability-color", "assemblyai": "assemblyai-color", "venice ai": "venice-color",
    "langsmith": "langsmith-color", "tripo ai": "tripo-color", "notion ai": "notion", "capcut ai": "capcut",
    "商汤 sensenova": "sensenova-color", "ai21 labs": "ai21", "小米 mimo code": "xiaomimimo",
    "brave search api": "brave-color", "谷歌": "google-color", "amd radeon cloud": "amdradeoncloud-color",
    "amazon polly": "aws-color", "novita sandbox": "novita-color",
}

# 领取链接常挂在汇总站上、但官网很明确的
SITES = {
    "deepgram": "deepgram.com", "datadog": "datadoghq.com", "algolia": "algolia.com", "hetzner": "hetzner.com",
    "atlassian": "atlassian.com", "grafana cloud": "grafana.com", "auth0": "auth0.com",
    "clickhouse cloud": "clickhouse.com", "cartesia": "cartesia.ai", "mintlify": "mintlify.com",
    "basecamp": "basecamp.com", "apify": "apify.com", "pipedream": "pipedream.com", "ionos cloud": "ionos.com",
    "upcloud": "upcloud.com", "weaviate cloud": "weaviate.io", "upstash vector": "upstash.com",
    "x premium": "x.com", "微信": "weixin.qq.com", "render": "render.com",
}

# 这些网址上挂的是别人家的内容，图标不代表产品
SHARED_HOSTS = ("forms.gle", "docs.google.com", "mp.weixin.qq.com", "weixin.qq.com", "github.com", "github.io", "x.com",
                "twitter.com", "t.co", "bit.ly", "linux.do", "v2ex.com", "youtube.com", "discord.gg", "discord.com",
                "t.me", "medium.com", "notion.site", "feishu.cn", "vercel.app", "netlify.app", "pages.dev", "apple.com",
                "play.google.com", "producthunt.com", "reddit.com", "news.ycombinator.com")
TWO_PART_TLDS = {"com.cn", "net.cn", "org.cn", "co.jp", "co.uk", "com.au", "co.kr", "com.tw", "com.hk"}


def _root(host: str) -> str:
    parts = host.split(".")
    return ".".join(parts[-3:] if ".".join(parts[-2:]) in TWO_PART_TLDS else parts[-2:])


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def site_host(product: str, links: list[tuple[str, str]]) -> str:
    """从这个产品的领取链接里挑它自己的官网；links = [(网址, link_kind)]。拿不准返回空串。"""
    name = product.strip().lower()
    if name in SITES:
        return SITES[name]
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.(ai|com|net|dev|io|app|org|cn|new)", name):
        return name
    want, official = _squash(product), ""
    for url, kind in links:
        host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
        if not host or any(host == s or host.endswith("." + s) for s in SHARED_HOSTS):
            continue
        root = _root(host)
        label = _squash(root.split(".")[0])
        if len(want) >= 3 and len(label) >= 3 and (label in want or want in label):
            return root
        if kind == "official" and not official:
            official = host
    return official


def to_tile(blob: bytes) -> bytes | None:
    """任意图标 → 128×128 不透明 PNG。整块带底色的铺满；透明底的垫白，浅色标垫深色。太小的不要。"""
    from PIL import Image
    im = Image.open(io.BytesIO(blob)).convert("RGBA")
    w, h = im.size
    if min(w, h) < 32:
        return None
    box = im.getchannel("A").point(lambda a: 255 if a > 16 else 0).getbbox()
    if not box:
        return None
    im = im.crop(box)
    w, h = im.size
    raw = im.resize((32, 32)).tobytes()
    seen = [p for p in zip(*(raw[n::4] for n in range(4))) if p[3] > 128]
    if not seen:
        return None
    mids = [im.getpixel(p) for p in ((w // 2, 1), (w // 2, h - 2), (1, h // 2), (w - 2, h // 2))]
    solid = len(seen) > 32 * 32 * 0.88 and 0.9 < w / h < 1.12 and all(p[3] > 240 for p in mids)
    if solid:
        bg, inner = mids[0][:3], SIZE
    else:
        light = sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b, _ in seen) / len(seen) > 215
        bg, inner = ((28, 29, 33) if light else (255, 255, 255)), 84
    k = inner / max(w, h)
    im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
    tile = Image.new("RGBA", (SIZE, SIZE), bg + (255,))
    tile.alpha_composite(im, ((SIZE - im.width) // 2, (SIZE - im.height) // 2))
    out = io.BytesIO()
    tile.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def _get(url: str) -> bytes:
    with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as resp:
        return resp.read(2_000_000)


def _save(name: str, blob: bytes) -> None:
    fetch.MEDIA.mkdir(parents=True, exist_ok=True)
    tmp = fetch.MEDIA / f"{name}.tmp{os.getpid()}"
    tmp.write_bytes(blob)
    os.replace(tmp, fetch.MEDIA / name)


def logo_for(product: str, links: list[tuple[str, str]], miss: dict, get=_get) -> str:
    """返回 media/xxx.png 或空串。miss 记没拿到的网址，两周内不再问。"""
    brand = BRANDS.get(product.strip().lower())
    if brand and not (BRAND_DIR / f"{brand}.png").exists():
        brand = None   # 自带图标是可以整个删掉的，删了就当普通产品
    host = "" if brand else site_host(product, links)
    if not brand and not host:
        return ""
    blob = (BRAND_DIR / f"{brand}.png").read_bytes() if brand else b""
    # 自带图标换了图，文件名跟着变，浏览器不会拿旧的
    name = f"logo-{brand}-{hashlib.md5(blob).hexdigest()[:6]}.png" if brand else f"logo-site-{fetch.safe_name(host)}.png"
    if (fetch.MEDIA / name).exists():
        return "media/" + name
    if not brand:
        if time.time() - float(miss.get(host) or 0) < RETRY_AFTER:
            return ""
        for h in dict.fromkeys((host, _root(host))):
            try:
                blob = get(FAVICON + quote(f"https://{h}", safe=""))
                break
            except Exception:  # noqa: BLE001 —— 没图标就退回首字母
                blob = b""
    try:
        tile = to_tile(blob) if blob else None
    except Exception as exc:  # noqa: BLE001 —— 图坏了
        fetch.log(f"羊毛雷达：{product} 的 logo 处理失败 {type(exc).__name__}")
        tile = None
    if not tile:
        if host:
            miss[host] = int(time.time())
        return ""
    _save(name, tile)
    miss.pop(host, None)
    return "media/" + name


def attach(items: list[dict]) -> int:
    """给每条优惠写上 logo 字段，返回有 logo 的条数。"""
    if importlib.util.find_spec("PIL") is None:   # 一张都做不了：说一次就走，也不记「没拿到」，装上后下一轮就有
        fetch.log("羊毛雷达：没装 Pillow，产品 logo 先用首字母代替；想要 logo 就照 README 第 2 步装上再跑一次")
        for it in items:
            it["logo"] = ""
        return 0
    miss = fetch.load_json(MISS_FILE, {}) or {}
    links: dict[str, list[tuple[str, str]]] = {}
    for it in items:
        links.setdefault(str(it.get("product") or ""), []).append((it.get("claim_url") or "", it.get("link_kind") or ""))
    with ThreadPoolExecutor(8) as pool:
        got = dict(zip(links, pool.map(lambda p: logo_for(p, links[p], miss), links)))
    for it in items:
        it["logo"] = got[str(it.get("product") or "")]
    fetch.write_json(MISS_FILE, miss)
    return sum(1 for it in items if it["logo"])
