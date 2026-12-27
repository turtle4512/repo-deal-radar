# repo-deal-radar: GitHub radar / AI deals radar

[中文](README.md) | English

![AI deals on one page](docs/images/hero.jpg)

| | |
|---|---|
| ![Deal radar](docs/images/deals.jpg) | ![GitHub radar](docs/images/github.jpg) |

![Deal details](docs/images/detail.jpg)

<sub>Screenshots show the Chinese UI with data fetched on 2026-12-28; check the official site before claiming.</sub>

Two radars that run on your own computer and share one phone-style web page. The page and the messages in the terminal are in Chinese.

- **GitHub radar** collects open-source projects from six web sources by default — GitHub Trending (daily and weekly), Hacker News, V2EX, Ruanyifeng Weekly and HelloGitHub (X and Grok are optional and off by default). With an AI endpoint configured it adds a one-line Chinese summary and three key points; without one it shows the repository's original description.
- **Deals radar** collects promo codes, free quotas, trials and credits for AI products. A model organises the text, then code checks it against the source: if the product, code or link is not in the original text it is dropped, and so are look-alike sites, resellers and shared accounts.

There are three parts: a Python collector, one static page, and an MCP server for AI assistants. The core uses only the Python standard library.

## Running in ten minutes (demo data)

You need Python 3.9 or later and git, on macOS or Linux. If macOS has no `python3`, run `xcode-select --install` first.

```bash
git clone https://github.com/turtle4512/repo-deal-radar.git
cd repo-deal-radar
python3 server.py --demo
```

If you downloaded a zip, skip `git clone`: unpack it and `cd repo-deal-radar`.

Open <http://127.0.0.1:8791> in a browser on this computer; a phone cannot reach this address. The ⇄ icon next to the title switches between the two radars. No packages to install, no X login, no AI endpoint.

The demo data is invented and labelled 【示例】 ("example"). It lives in `data/demo/` and never mixes with real data. **When you are done, press Ctrl+C in the terminal**, otherwise the next step will report that the port is taken. To use another port (put it in `.env` to make it permanent):

```bash
GH_RADAR_PORT=9000 python3 server.py --demo
```

## Using real data

The GitHub radar enables six web sources by default (GitHub Trending daily/weekly, Hacker News, V2EX, Ruanyifeng Weekly and HelloGitHub) and **works without an AI endpoint or `gh`**: without AI it shows each repository's original description, and without `gh` or a `gh` login it falls back to the public GitHub API (60 requests/hour unauthenticated; if rate-limited it prints the next steps and keeps everything fetched so far). X and Grok are optional and off by default. The deals radar needs an AI endpoint to extract offers.

**1. Set an AI endpoint (needed for the deals radar and Chinese summaries; skip if you only want GitHub radar with original descriptions).** Any OpenAI-compatible address works, including a local model.

```bash
cp .env.example .env
```

Edit `.env`: set `AI_BASE_URL` (usually ends in `/v1`) and `AI_MODEL`, plus `AI_API_KEY` if your endpoint needs one. `.env` is git-ignored.

**2. Optional: install Pillow and mcp.** You can skip this and go to step 3. Pillow provides product logos (without it you get letter tiles). mcp is only needed for AI assistants and requires Python 3.10 or later; on 3.9 pip prints `Ignoring mcp` and skips it, which affects nothing else.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

**3. Run one round, then open the page.** If you skipped step 2, use `python3` everywhere in place of `.venv/bin/python`. If the demo server is still running, stop it with Ctrl+C first.

```bash
DEALS_AI_BUDGET=30 .venv/bin/python fetch.py
.venv/bin/python server.py
```

- Without `.env`, the GitHub radar still fetches all six web sources and writes `public/data.json`; the deals radar notes that AI is not configured and skips its part.
- Without a `gh` login or `GITHUB_TOKEN`: the six sources often add up to more than a hundred repositories, so the first round is rate-limited after about 60. What was fetched is saved and shown; run it again an hour later to fill in the rest, or run `gh auth login` first.
- With `.env`, the deals radar asks the AI endpoint one question first. If the address, key or model is wrong, it stops right there and says what to change.
- 抓取失败 ("fetch failed") or 未抓全 ("incomplete") lines for a single source are fine: that site could not be reached this time and the others carry on.
- The page opens on the GitHub radar; use ⇄ to switch to the deals radar. If 限时优惠 ("limited-time") shows 0, tap 长期免费 ("always free") or 全部 ("all").

`DEALS_AI_BUDGET=30` caps this round at 30 model calls, not counting the first question, so you can try it out. If the log says the calls ran out (次数用完了), run it again to continue with the rest. Without it the defaults apply: at most 500 calls and 45 minutes per round. The first round costs the most; sources already processed are cached.

**The ⟳ icon at the top right of the page also runs a real round**, using the limits in `.env`. To keep a cap at all times, put `DEALS_AI_BUDGET=30` in `.env`. Its log is `logs/fetch.log`; look there when the page says 没抓成 ("the round failed"). In demo mode ⟳ does not fetch anything.

**4. Optional: install GitHub CLI (higher quota + add projects by hand).** Installing the [GitHub CLI](https://cli.github.com) and signing in with `gh auth login` raises the GitHub metadata quota from 60 to 5,000 requests/hour (setting `GITHUB_TOKEN` in the environment or in `.env` works too). The + button on the GitHub radar's favourites page (收藏) also uses `gh`; adding from a screenshot needs `AI_VISION_MODEL` in `.env` as well.

**5. Optional: schedule it.** The program has no scheduler of its own. The settings switch 每天 8 点、20 点自动收集 ("collect daily at 08:00 and 20:00") only stores your choice, so you have to set up the schedule yourself. On Linux use cron (`crontab -e`):

```
0 8,20 * * * cd /path/to/repo-deal-radar && mkdir -p logs && .venv/bin/python fetch.py >> logs/fetch.log 2>&1
```

On macOS use [`deploy/fetch.plist.example`](deploy/fetch.plist.example) with your own paths; the steps are in the comment at the top of the file. If you made a `.venv`, use the full path of `.venv/bin/python` there too.

## Common errors

| You see | What to do |
|---|---|
| 还没填 AI 接口 (AI endpoint not set) | fine if you only use GitHub radar; for the deals radar or Chinese summaries, create `.env` as in step 1 and set `AI_BASE_URL` and `AI_MODEL` |
| 密钥不对 (wrong key) | check `AI_API_KEY` in `.env`: is it complete, and does it belong to this endpoint? |
| 型号不对 (wrong model) | `AI_MODEL` must match the name in your endpoint's documentation exactly |
| 地址不对 / 连不上 (wrong address / cannot connect) | check `AI_BASE_URL`, which usually ends in `/v1`; for a local model, check that it is running |
| GitHub 公开接口触发限流 (public GitHub API rate limit) | 60 req/h unauthenticated; fetched items are saved. Run again after reset to fill in the rest, install [gh](https://cli.github.com) and run `gh auth login`, or set `GITHUB_TOKEN` (environment or `.env`) |
| 端口 … 已经有程序在用 (port in use) | press Ctrl+C in the earlier terminal, or set another `GH_RADAR_PORT` |
| 没装 GitHub CLI (gh not installed) | fetching falls back to the public GitHub API automatically; install [gh](https://cli.github.com) and run `gh auth login` for adding projects by hand or higher quota |

After changing `.env` or `config.json`, stop `server.py` and start it again before pressing ⟳.

## Configuration

`.env` holds the address, model, key and port; each entry is explained in [`.env.example`](.env.example). Everything else is in [`config.json`](config.json):

| Key | Meaning |
|---|---|
| `min_faves` / `language` / `bloggers` | display threshold (likes for X posts, stars for web sources), post language, followed accounts; read only on the first start with real data, after that the settings page (设置) wins; followed accounts do nothing until X is on |
| `utc_offset_hours` | time zone for "today" and deadlines; default 9 (Tokyo), 0 for UTC |
| `sources` | a switch per source, each toggleable individually; the six GitHub web sources (`github-hn`, `github-v2ex`, `ruanyf-weekly`, `hellogithub`, `github-trending-daily`, `github-trending-weekly`) are on by default, `x`, `grok` and `smzdm` are off; a source that is not listed is off |
| `x.*` | X / Grok commands and search terms, see the next section |
| `hn_queries` / `smzdm_issues` | deals radar Hacker News searches, smzdm article addresses |
| `ai.extra_body` | merged into every AI request as is, e.g. `{"thinking": {"type": "disabled"}}` for endpoints that need it to turn thinking off |
| `user_agent` | the name sent when fetching pages |

`smzdm` is off by default because its pages forbid reproduction without written permission. Terms of the sources are listed in [THIRD_PARTY.md](THIRD_PARTY.md).

## The X source (optional, off by default)

Not planning to connect X? Skip to "Checking rules".

**Read the risks first.** According to the [X Terms of Service](https://x.com/en/tos) as read on 2026-12-27 (both the version effective 2026-10-09 and the one effective 2027-01-17):

- **Crawling or scraping in any form, for any purpose, is expressly prohibited** without X's prior written consent. Access is allowed only through X's published interfaces.
- Accounts that break this can be limited or suspended. The terms also set liquidated damages for accessing very large numbers of posts, and helping or inducing others to break the terms counts as breaking them.
- Posts belong to their authors. X's [developer policy](https://docs.x.com/developer-terms/policy) restricts redistributing post content and requires deleting content that was deleted on X. Do not publish your collected `public/data.json`.

The compliant route is the official X API behind a small wrapper command. Tools that reuse a browser login can get the account suspended, and those credentials are your account: never commit or share them. This project ships no such tool and does not explain how to extract credentials.

**What you bring:** a command that can reach X, handles its own login, and supports these four calls, printing JSON to standard output:

| Call | Output |
|---|---|
| `<cmd> search <query> --type top --format json -n 40 [--all --max-pages 2]` | `{"items": [post, …]}` or `[post, …]` |
| `<cmd> tweet <id> --format json` | one post |
| `<cmd> thread <id> --format json` | `{"items": [post, …]}` or `[post, …]` |
| `<cmd> user <handle> --format json` | `{"screenName", "name", "profileImageUrl"}` |

A post is `{"id", "text", "likeCount", "createdAt", "user": {"screenName", "restId"}}`, with `createdAt` like `Sat Dec 26 08:00:00 +0000 2026`. `test_x_command_contract` in [`tests/test_setup.py`](tests/test_setup.py) contains a minimal example.

Then set `x.command` in `config.json` to your command (e.g. `["python3", "/path/to/my_x.py"]`) and `sources.x` to `true`.

`x.grok_command` is a second optional route (off by default): the command receives a question and prints `{"ok": true, "status_links": [{"url": "…"}]}`. It only runs when `sources.grok` is `true` and X is enabled; leave it empty to skip it.

## Checking rules

Every deal has to pass these checks, implemented in `fetch_deals.py`:

- The product name, promo code and claim link must really appear in the source text. Codes invented by the model are removed; an entry with neither a link nor a code is dropped.
- Links that belong to a different company than the product are dropped, and so are domains imitating an official site.
- Top-up resellers, shared accounts, group purchases and pay-on-your-behalf services are dropped.
- Entries merge directly only when the code or the campaign link is the same. Otherwise the model is asked twice and both answers must agree.
- A claim such as "someone got it" must come with a quote; a quote that is not in the source text is removed.
- Entries that nobody confirmed and that are not official are labelled 未证实 ("unconfirmed"). Sources that state they checked the official page also count as official.

Those are the things code checks. The one-line description of an offer is written by the model and cannot be checked by code, so the official page always has the final word.

## API

The server binds to `127.0.0.1` only. It has no login, so do not expose the port to the internet.

If you changed the port, change 8791 here too.

```bash
curl -s http://127.0.0.1:8791/api/health
curl -s "http://127.0.0.1:8791/api/repos?q=slides&sort=stars"
curl -s -G http://127.0.0.1:8791/api/deals --data-urlencode "type=优惠码"
curl -s http://127.0.0.1:8791/api/state
```

The two searches always return something in demo mode (`--demo`); with real data they return `"count":0` when nothing matches. `type` can be 优惠码 (promo code), 免费试用 (free trial), 免费额度 (free quota), 限时免费 (free for a limited time), 学生/开源福利 (student / open-source perk), 云赠金 (cloud credits) or 额度活动 (quota event).

| Endpoint | Description |
|---|---|
| `GET /api/repos` | all projects. `q` searches; `sort` is `latest`/`stars`/`likes`/`recommenders`; `fav` is `want`/`tried`; `min_likes` sets a threshold |
| `GET /api/repos/<owner>/<repo>` | one project with posts and favourite state |
| `GET /api/deals` | all deals. `q`, `product`, `type`, `fav` |
| `GET /api/deals/<id>` | one deal |
| `GET /api/index`, `/api/index/points`, `/api/deals/index` | compact indexes for the page's first screen |
| `GET /api/state`, `POST /api/state` | favourites and settings |
| `GET /api/refresh`, `POST /api/refresh` | whether a round is running; start one now |
| `GET /api/health` | liveness |
| `POST /api/blogger`, `/api/deal-blogger` | follow an account |
| `POST /api/resolve`, `/api/favorite-repo` | add by hand: find candidates, then confirm |

GET lists carry an `ETag`; repeat with `If-None-Match` to get a 304 when nothing changed.

## MCP

Needs Python 3.10 or later and step 2 above. No `.venv` yet, or `.venv/bin/python --version` says 3.9? Install a newer Python (say 3.12), delete `.venv`, and do step 2 with `python3.12 -m venv .venv` as its first line.

Keep `server.py` running. With Claude Code, for example, run this in the repository folder; if the second line lists `radar`, it is connected:

```bash
claude mcp add radar -- "$PWD/.venv/bin/python" "$PWD/radar_mcp.py"
claude mcp list
```

Six tools: `search_github_projects`, `get_github_project`, `search_deals`, `get_deal`, `list_favorites`, `set_favorite`. They only query and edit favourites; they never claim an offer for you. If the server is not at the default address, set `RADAR_URL` in the MCP client's environment.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests only talk to localhost. They print many access-log lines; what matters is `OK` on the last line. Without Pillow, mcp or Node.js the few tests that need them are skipped; if you installed them in `.venv`, run the tests with `.venv/bin/python`.

## Licence

The code is [MIT](LICENSE) (© 2026 turtle4512). Icons, trademarks and content from the sources are not covered; see [THIRD_PARTY.md](THIRD_PARTY.md). Read [CONTRIBUTING.md](CONTRIBUTING.md) before changing code.
