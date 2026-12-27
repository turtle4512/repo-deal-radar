"""调任意 OpenAI 兼容接口（POST {AI_BASE_URL}/chat/completions）的小客户端。只用标准库。

.env 里填：
  AI_BASE_URL       接口地址，一般以 /v1 结尾
  AI_API_KEY        密钥；本地模型不要密钥就留空
  AI_MODEL          整理文字用的型号
  AI_VISION_MODEL   看截图用的型号；不填就用不了「截图收藏」，别的不受影响
"""
from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.request

import radar_config  # noqa: F401 —— 导入时会把 .env 读进来

_MODEL_ENV = {"text": "AI_MODEL", "vision": "AI_VISION_MODEL"}


class AuxAIError(RuntimeError):
    """没配置、连不上、或接口报错。消息说清该改哪里，不带密钥。

    fatal：密钥、型号、地址、余额的问题，再问多少次都一样。
    transient：超时、限流、对方出错，过一会儿可能就好。
    """

    def __init__(self, message: str, fatal: bool = False, transient: bool = False):
        super().__init__(message)
        self.fatal = fatal
        self.transient = transient


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None  # 不跟跳转：urllib 会把密钥一起带到新地址去


_opener = urllib.request.build_opener(_NoRedirect)


def _setting(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def configured(kind: str = "text") -> bool:
    return bool(_setting("AI_BASE_URL") and _setting(_MODEL_ENV[kind]))


def _explain(code: int, raw: str, model: str, base: str) -> AuxAIError:
    """HTTP 报错 → 人看得懂的话：先说该改 .env 的哪一项，再附接口原话。"""
    try:
        err = json.loads(raw)["error"]
        said = str(err["message"] if isinstance(err, dict) else err)
    except (ValueError, KeyError, TypeError):
        said = raw
    said = " ".join(said.split())[:200].rstrip(".。 ")
    low = said.lower()
    fatal = transient = False
    if code == 401:
        hint, fatal = "密钥不对。检查 .env 的 AI_API_KEY：有没有贴全、是不是这个接口的", True
    elif code == 402 or (code == 429 and re.search(r"quota|billing|balance|credit|余额|欠费", low)):
        hint, fatal = "这个密钥没有可用额度了。去接口那边充值或换一个密钥", True
    elif code == 429:
        hint, transient = "问得太快，被限流了。过一会儿再跑；常遇到就在 .env 里写 DEALS_AI_WORKERS=1", True
    elif code == 403:
        hint = "接口不让用。检查 .env 的 AI_API_KEY 有没有权限用这个型号"
    elif code in (400, 404) and re.search(r"model\b.{0,80}\b(?:not|no|invalid|unknown|unsupported)\b|"
                                          r"\b(?:no|invalid|unknown|unsupported) model\b|型号|模型不存在", low):
        hint, fatal = f"型号不对。检查 .env 的 AI_MODEL（现在是 {model}），要写接口文档里的型号名", code == 404
    elif code == 400:
        hint = "接口不接受这个请求。改过 config.json 的 ai.extra_body 就先改回 {}"
    elif code == 404 or 300 <= code < 400:
        hint, fatal = f"地址不对。检查 .env 的 AI_BASE_URL（现在是 {base}），一般以 /v1 结尾", True
    elif code >= 500:
        hint, transient = "接口那边出错了，过一会儿再试", True
    else:
        hint = "接口报错"
    return AuxAIError(f"{hint}。接口返回 {code}" + (f"：{said}" if said else ""), fatal, transient)


def chat(consumer: str, kind: str, messages: list, timeout: int = 180, max_tokens: int | None = None,
         extra: dict | None = None) -> dict:
    """问一次，返回 {"text": 回答, "model": 型号}。失败抛 AuxAIError，不重试（重试由调用方决定）。"""
    if not configured(kind):
        raise AuxAIError(f"AI 接口没配置：在 .env 里填 AI_BASE_URL 和 {_MODEL_ENV[kind]}（没有 .env 就先 cp .env.example .env）", True)
    model, key = _setting(_MODEL_ENV[kind]), _setting("AI_API_KEY")
    base = _setting("AI_BASE_URL").rstrip("/")
    url = base
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    if not url.startswith(("http://", "https://")):
        raise AuxAIError("AI_BASE_URL 要以 http:// 或 https:// 开头，检查 .env", True)
    shown = re.sub(r"\?.*", "", re.sub(r"//[^/]*@", "//", base))   # 地址里夹带的账号、参数不往外说

    def hide(s: str) -> str:
        return s.replace(key, "***") if key else s
    body = {"model": model, "messages": messages, "stream": False, **(extra or {})}
    if max_tokens:
        body["max_tokens"] = max_tokens
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": f"{consumer}/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise _explain(exc.code, hide(exc.read(2000).decode("utf-8", "replace")), model, shown) from None
    except ValueError as exc:  # 回的不是 JSON（多半是个网页），或密钥里混进了不能放进请求头的字
        why = "密钥里有中文或特殊字符，检查 .env 的 AI_API_KEY" if isinstance(exc, UnicodeEncodeError) \
            else f"回来的不是 JSON，地址多半不对。检查 .env 的 AI_BASE_URL（现在是 {shown}），一般以 /v1 结尾"
        raise AuxAIError(why) from None
    except (OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            raise AuxAIError(f"AI 接口 {timeout} 秒没答完。换快一点的型号，或在 .env 里把 DEALS_AI_TIMEOUT 调大", transient=True) from None
        if isinstance(reason, (ConnectionResetError, http.client.IncompleteRead)):
            raise AuxAIError("AI 接口中途断开了，过一会儿再试", transient=True) from None
        raise AuxAIError(f"连不上 {shown}。检查 .env 的 AI_BASE_URL、网络，本地模型看看开了没有"
                         f"（{hide(str(reason))[:120]}）", True) from None
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AuxAIError("AI 接口的回答里没有 choices[0].message.content，它可能不是 OpenAI 兼容格式") from None
    if isinstance(text, list):  # 有的接口把正文拆成 [{"type":"text","text":"…"}]
        text = "".join(str(p.get("text") or "") for p in text if isinstance(p, dict))
    return {"text": str(text or ""), "model": str(data.get("model") or model)}
