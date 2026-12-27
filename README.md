# repo-deal-radar：GitHub 雷达 / 羊毛雷达

中文 | [English](README.en.md)

![AI 羊毛，一页看完](docs/images/hero.jpg)

| | |
|---|---|
| ![羊毛雷达](docs/images/deals.jpg) | ![GitHub 雷达](docs/images/github.jpg) |

![优惠详情](docs/images/detail.jpg)

<sub>截图里的数据是 2026-12-28 抓的，优惠以官网为准。</sub>

跑在你自己电脑上的两个雷达，合在一个手机样式的网页里：

- **GitHub 雷达**：默认收 GitHub 日榜、GitHub 周榜、Hacker News、V2EX、阮一峰周刊、HelloGitHub 六个网页来源推荐的开源项目（X 和 Grok 可选、默认关）；填了 AI 接口会补中文一句话介绍和三条要点，没填就直接显示仓库原介绍。
- **羊毛雷达**：收 AI 产品的优惠码、免费额度、试用和赠金。AI 负责整理，代码再对着原文核对：产品、优惠码、链接在原文里找不到的不收，冒牌站、代充、合租不收。

三个部分：Python 抓取端、一个静态网页、一个给 AI 助手用的 MCP。核心只用 Python 标准库。

## 十分钟跑起来（示例数据）

要有 Python 3.9 或更新版本和 git，系统是 macOS 或 Linux。macOS 没有 `python3` 时先运行 `xcode-select --install`。

```bash
git clone https://github.com/turtle4512/repo-deal-radar.git
cd repo-deal-radar
python3 server.py --demo
```

下载的是 zip 就不用 `git clone`，解压后直接 `cd repo-deal-radar`。

用这台电脑的浏览器打开 <http://127.0.0.1:8791>，手机打不开这个地址。点标题旁的 ⇄ 在两个雷达之间切换。不用装依赖，不用登录 X，也不用 AI 接口。

示例数据全是编造的，带「【示例】」字样，存在 `data/demo/`，不会混进真数据。**看完回到终端按 Ctrl+C 停掉**，不然下一步会说端口被占。想换端口（长期换就写进 `.env`）：

```bash
GH_RADAR_PORT=9000 python3 server.py --demo
```

## 换成真数据

GitHub 雷达默认开六个网页来源（GitHub 日榜、GitHub 周榜、Hacker News、V2EX、阮一峰周刊、HelloGitHub），**不填 AI 接口、不装 `gh` 也能直接抓**：没填 AI 就显示仓库原介绍，没装或没登录 `gh` 时走 GitHub 公开接口（未登录每小时 60 次，限流会提示下一步并保留已抓到的项目）。X 和 Grok 可选、默认关。羊毛雷达需要 AI 接口来整理优惠。

**1. 填 AI 接口（羊毛雷达和中文介绍需要；只看 GitHub 雷达原介绍可跳过）。** 任意 OpenAI 兼容的地址都行，包括本地模型。

```bash
cp .env.example .env
```

打开 `.env`，填 `AI_BASE_URL`（一般以 `/v1` 结尾）、`AI_MODEL`，需要密钥的再填 `AI_API_KEY`。`.env` 不会进 git。

**2. 可选：装 Pillow 和 mcp。** 不装也能用，直接看第 3 步。Pillow 用来配产品 logo，不装就显示首字母色块；mcp 只有接 AI 助手时才要，需要 Python 3.10 以上，3.9 会提示 `Ignoring mcp` 并跳过，不影响别的。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

**3. 抓一轮，再打开网页。** 跳过了第 2 步的，把 `.venv/bin/python` 都换成 `python3`。示例服务还开着的话，先按 Ctrl+C 停掉。

```bash
DEALS_AI_BUDGET=30 .venv/bin/python fetch.py
.venv/bin/python server.py
```

- 没填 `.env` 时：GitHub 雷达照常抓完 6 个网页来源并写出数据，羊毛雷达提示缺 AI 接口后跳过。
- 没装或没登录 `gh`、也没有 `GITHUB_TOKEN` 时：六个来源合起来常有一百多个仓库，第一轮抓到约 60 个就会限流。已抓到的照常保存、页面能看；一小时后再跑一次就接着补没抓到的，或先运行 `gh auth login` 再跑。
- 填了 `.env` 时：羊毛雷达开头会先问一次 AI 接口；地址、密钥或型号不对，马上停下来告诉你改哪里。
- 中间出现「抓取失败」或单个来源「未抓全」不要紧，那个网站这次没连上，其余来源照常抓。
- 打开网页默认看 GitHub 雷达，点 ⇄ 切到羊毛雷达。「限时优惠」是 0 就点「长期免费」或「全部」。

`DEALS_AI_BUDGET=30` 表示这一轮最多调 30 次模型（不算开头那一次），先试试水；日志说次数用完了，再跑一次就接着做没轮到的。去掉它就是默认上限：一轮最多 500 次、45 分钟。第一轮最费，之后同一条来源有缓存，不重复问。

**页面右上角的 ⟳ 也会真抓一轮**，按 `.env` 里的上限来。想一直限制次数，就在 `.env` 里写 `DEALS_AI_BUDGET=30`。它的日志在 `logs/fetch.log`，页面说「没抓成」时去那里看原因。示例模式下点 ⟳ 不会真抓。

**4. 可选：装 GitHub CLI（提高额度 + 手动加项目）。** 装 [GitHub CLI](https://cli.github.com) 并运行 `gh auth login`，GitHub 仓库信息接口限额会从每小时 60 次升到 5000 次（也可以在环境变量或 `.env` 里设 `GITHUB_TOKEN`）。GitHub 雷达「收藏」页的 + 手动加仓库也需要 `gh`；用截图加，还要在 `.env` 填 `AI_VISION_MODEL`。

**5. 可选：定时跑。** 程序自己不定时。设置页的「每天 8 点、20 点自动收集」现在只保存开关，要真的定时得自己设。Linux 用 cron（`crontab -e`）：

```
0 8,20 * * * cd /path/to/repo-deal-radar && mkdir -p logs && .venv/bin/python fetch.py >> logs/fetch.log 2>&1
```

macOS 用 [`deploy/fetch.plist.example`](deploy/fetch.plist.example)，把里面的路径改成自己的，装法写在文件开头的注释里。装过 `.venv` 的，Python 也改成 `.venv/bin/python` 的完整路径。

## 常见报错

| 看到 | 怎么办 |
|---|---|
| 还没填 AI 接口 | 只看 GitHub 雷达不用管；要开羊毛雷达或中文介绍，照第 1 步建 `.env` 填 `AI_BASE_URL` 和 `AI_MODEL` |
| 密钥不对 | 检查 `.env` 的 `AI_API_KEY`：有没有贴全，是不是这个接口的 |
| 型号不对 | `AI_MODEL` 要写接口文档里的型号名，一字不差 |
| 地址不对、连不上 | 检查 `AI_BASE_URL`，一般以 `/v1` 结尾；本地模型看看开了没有 |
| GitHub 公开接口触发限流 | 未登录每小时 60 次，已抓到的会保存。等恢复后再跑一次接着补齐，或装 [gh](https://cli.github.com) 并运行 `gh auth login`，或在环境变量（或 `.env`）里设 `GITHUB_TOKEN` |
| 端口 … 已经有程序在用 | 回到之前那个终端按 Ctrl+C，或用 `GH_RADAR_PORT` 换一个 |
| 没装 GitHub CLI | 装 [gh](https://cli.github.com)，再运行 `gh auth login`；抓取会自动改走公开接口，手动加项目时需要 `gh` |

改了 `.env` 或 `config.json`，要把 `server.py` 停掉重开，再点 ⟳ 才生效。

## 配置

`.env` 放地址、型号、密钥和端口，每一项的说明写在 [`.env.example`](.env.example) 里。[`config.json`](config.json) 放其余设置：

| 项 | 作用 |
|---|---|
| `min_faves` / `language` / `bloggers` | 页面显示门槛（X 按点赞数、网页来源按仓库星数）、推文语言、盯的博主；只在第一次用真数据启动时读，之后以设置页为准；博主要开了 X 才有用 |
| `utc_offset_hours` | 按哪个时区算「今天」和截止时间，默认 9（东京），北京时间写 8 |
| `sources` | 每个来源的开关，都能逐个关；GitHub 雷达的 6 个网页来源（`github-hn`、`github-v2ex`、`ruanyf-weekly`、`hellogithub`、`github-trending-daily`、`github-trending-weekly`）默认开，`x`、`grok`、`smzdm` 默认关；没写的来源当关 |
| `x.*` | X / Grok 命令行工具和搜索词，见下一节 |
| `hn_queries` / `smzdm_issues` | 羊毛雷达的 Hacker News 搜索词、什么值得买的文章地址 |
| `ai.extra_body` | 原样并进每次 AI 请求。比如有的接口要写 `{"thinking": {"type": "disabled"}}` 来关掉思考 |
| `user_agent` | 抓网页时报的名字 |

`smzdm` 默认关，因为它的页面写明未经书面许可不得转载。各来源的条款见 [THIRD_PARTY.md](THIRD_PARTY.md)。

## X 来源（可选，默认关）

不打算接 X 的，直接跳到「核对规则」。

**先看风险。** 按 2026-12-27 读到的 [X 服务条款](https://x.com/en/tos)（2026-10-09 生效版和 2027-01-17 生效版都这样写）：

- 没有 X 事先书面同意，**任何形式、任何目的的抓取都明文禁止**，只能走 X 公布的接口。
- 违反的账号可能被限制或封停。条款还写了大量访问帖子的违约金，帮助或诱使别人违反也算违反。
- 推文的版权属于作者。X 的[开发者政策](https://docs.x.com/developer-terms/policy)限制转发推文内容，并要求在原推删除后跟着删。别把抓到的 `public/data.json` 公开出去。

合规的做法是申请 X 官方 API，写个小命令包一层。用浏览器登录态的抓取工具有封号风险，登录凭据等于你的账号，别提交、别发给别人；本项目不带这类工具，也不教怎么取凭据。

**你要自备什么：** 一个能访问 X 的命令，自己管好登录，并支持下面四种调用，把 JSON 打到标准输出：

| 调用 | 输出 |
|---|---|
| `<命令> search <搜索词> --type top --format json -n 40 [--all --max-pages 2]` | `{"items": [推文, …]}` 或 `[推文, …]` |
| `<命令> tweet <id> --format json` | 一条推文 |
| `<命令> thread <id> --format json` | `{"items": [推文, …]}` 或 `[推文, …]` |
| `<命令> user <账号名> --format json` | `{"screenName", "name", "profileImageUrl"}` |

一条推文是 `{"id", "text", "likeCount", "createdAt", "user": {"screenName", "restId"}}`，`createdAt` 形如 `Sat Dec 26 08:00:00 +0000 2026`。[`tests/test_setup.py`](tests/test_setup.py) 的 `test_x_command_contract` 里有一个最小的例子。

然后在 `config.json` 里把 `x.command` 改成你的命令（比如 `["python3", "/path/to/my_x.py"]`），把 `sources.x` 改成 `true`。

`x.grok_command` 是另一条可选的路（默认关）：命令收到一个问题，输出 `{"ok": true, "status_links": [{"url": "…"}]}`。需要同时把 `sources.grok` 设为 `true` 且开着 X 才会启用，留空就不用。

## 核对规则

羊毛雷达的每一条都要过这几关，代码在 `fetch_deals.py`：

- 产品名、优惠码、领取链接必须真的出现在原文里；AI 编的码会被去掉，没有链接也没有码的不收。
- 链接和产品不是一家的不收；仿冒官网的域名不收。
- 代充、合租、拼车、账号共享、代付不收。
- 码相同或活动链接相同才直接合并；其余由 AI 问两遍，两遍都说是同一个才合。
- 「有人领到」这类说法要附原话，原话在原文里找不到就去掉。
- 没人明说领到、也不是官方公布的，页面上标「未证实」。来源自己写明对照过官方页面的，也算「官方」。

代码核对的是上面这些。优惠说明那句话是 AI 概括的，代码核不了，是否有效以官方页面为准。

## 接口

服务只绑 `127.0.0.1`。没有登录，别把端口开到公网。

换过端口的，下面的 8791 也要换。

```bash
curl -s http://127.0.0.1:8791/api/health
curl -s "http://127.0.0.1:8791/api/repos?q=slides&sort=stars"
curl -s -G http://127.0.0.1:8791/api/deals --data-urlencode "type=优惠码"
curl -s http://127.0.0.1:8791/api/state
```

带 `q` 和 `type` 的两条在示例模式（`--demo`）下一定有结果；真数据里没有对上的就回 `"count":0`。`type` 可以填：优惠码、免费试用、免费额度、限时免费、学生/开源福利、云赠金、额度活动。

| 接口 | 说明 |
|---|---|
| `GET /api/repos` | 全部项目。`q` 搜索；`sort` 取 `latest`/`stars`/`likes`/`recommenders`；`fav` 取 `want`/`tried`；`min_likes` 设门槛 |
| `GET /api/repos/<owner>/<repo>` | 单个项目，带推文和收藏状态 |
| `GET /api/deals` | 全部优惠。`q`、`product`、`type`、`fav` |
| `GET /api/deals/<id>` | 单条优惠 |
| `GET /api/index`、`/api/index/points`、`/api/deals/index` | 页面首屏用的精简索引 |
| `GET /api/state`、`POST /api/state` | 收藏和设置 |
| `GET /api/refresh`、`POST /api/refresh` | 看有没有在抓、马上抓一轮 |
| `GET /api/health` | 活着没有 |
| `POST /api/blogger`、`/api/deal-blogger` | 加盯的博主 |
| `POST /api/resolve`、`/api/favorite-repo` | 手动收藏：先找候选，再确认 |

GET 列表带 `ETag`，用 `If-None-Match` 重查，没变就回 304。

## MCP

要 Python 3.10 或更新版本，而且要做过上面第 2 步。没有 `.venv`，或 `.venv/bin/python --version` 显示 3.9 的：装一个新的 Python（比如 3.12），删掉 `.venv`，再做第 2 步，第一行改用 `python3.12 -m venv .venv`。

`server.py` 要一直开着。以 Claude Code 为例，在仓库目录里运行；第二行能看到 `radar` 就是接上了：

```bash
claude mcp add radar -- "$PWD/.venv/bin/python" "$PWD/radar_mcp.py"
claude mcp list
```

六个工具：`search_github_projects`、`get_github_project`、`search_deals`、`get_deal`、`list_favorites`、`set_favorite`。只查询和改收藏，不替你申请优惠。服务不在默认地址时，给 MCP 设环境变量 `RADAR_URL`。

## 测试

```bash
python3 -m unittest discover -s tests
```

测试只连本机，跑的时候会刷很多访问记录，看最后一行是 `OK` 就行。没装 Pillow、mcp 或 Node.js 时，对应的几条会跳过；装在 `.venv` 里的，用 `.venv/bin/python` 跑。

## 许可

代码用 [MIT](LICENSE)（© 2026 turtle4512）。图标、商标和各来源的内容不在其中，见 [THIRD_PARTY.md](THIRD_PARTY.md)。想改代码先看 [CONTRIBUTING.md](CONTRIBUTING.md)。
