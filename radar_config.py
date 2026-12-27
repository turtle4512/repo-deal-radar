"""读配置：config.json（能公开的行为设置）+ .env（地址、型号、密钥这类只属于本机的）。只用标准库。

- .env 里的值不会盖掉已经在环境变量里的值，所以临时改一次可以写成 `GH_RADAR_PORT=9000 python3 server.py`。
- config.json 写坏了（不是合法 JSON）就直接报错退出，不悄悄用默认值。
"""
from __future__ import annotations

import json
import os
import re
from datetime import timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
_ENV_LINE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def load_env(path: Path | None = None) -> None:
    """把 .env 读进环境变量。认 KEY=值、引号、# 注释；已有的环境变量优先，空值当没写。"""
    path = path or Path(os.environ.get("GH_RADAR_ENV") or HERE / ".env")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        m = _ENV_LINE.match(line)
        if not m or line.lstrip().startswith("#"):
            continue
        key, val = m.group(1), m.group(2)
        if val[:1] in ("'", '"'):
            end = val.find(val[0], 1)
            val = val[1:end] if end > 0 else val[1:]
        else:
            val = re.sub(r"(^|\s)#.*$", "", val).strip()
        if val:
            os.environ.setdefault(key, val)


load_env()
CONFIG_FILE = Path(os.environ.get("GH_RADAR_CONFIG") or HERE / "config.json")


def _load_config() -> dict:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise SystemExit(f"{CONFIG_FILE} 不是合法的 JSON：{exc}") from exc
    return data if isinstance(data, dict) else {}


CONFIG = _load_config()


def reload(path: Path | None = None) -> dict:
    """重新读取 config.json（测试或外部改了配置文件路径时用）。"""
    global CONFIG_FILE, CONFIG
    if path is not None:
        CONFIG_FILE = Path(path)
    CONFIG = _load_config()
    return CONFIG


def get(path: str, default=None):
    """get("x.command", [])：按点号一层层取，没写就用 default。"""
    cur = CONFIG
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def source_on(name: str, default: bool = False) -> bool:
    """config.json 的 sources 里这个来源开没开。没写的按 default（默认关：新来源要自己点头才抓）。"""
    return get(f"sources.{name}", default) is True


def utc_offset_hours() -> int:
    val = get("utc_offset_hours", 9)
    if isinstance(val, bool) or not isinstance(val, int) or not -12 <= val <= 14:
        raise SystemExit("config.json 的 utc_offset_hours 要写 -12 到 14 的整数，比如北京时间写 8")
    return val


TZ = timezone(timedelta(hours=utc_offset_hours()))
UTC_OFFSET = f"{'-' if utc_offset_hours() < 0 else '+'}{abs(utc_offset_hours()):02d}:00"
