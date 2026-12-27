# 第三方来源 / Third-party sources

本仓库的 MIT 许可只管自己写的代码。下面这些各有各的主人。查看日期都是 2026-12-27；条款会变，用之前自己再看一遍。

The MIT licence of this repository covers its own code only. Everything below belongs to others. Checked on 2026-12-27; terms change, so read them again before relying on this list.

## 仓库里带着的 / Shipped in this repository

| 内容 / What | 来源 / From | 许可 / Licence |
|---|---|---|
| `brand-logos/*.png`（112 个，未改动 / unmodified） | npm [`@lobehub/icons-static-png`](https://www.npmjs.com/package/@lobehub/icons-static-png) 2.13.0，`light/` | MIT, © 2023 LobeHub，全文 / text: [`brand-logos/LICENSE`](brand-logos/LICENSE) |
| 页面里的 GitHub 标志 / GitHub mark in `public/index.html` | [Octicons](https://github.com/primer/octicons)，路径略有简化 / path slightly simplified | MIT, © 2019 GitHub Inc.，全文同上，版权行不同 / same MIT text with this copyright line |
| 页面里的其他图标 / other icons in `public/index.html` | 和常见图标库逐个比过，没有对上的 / compared with common icon sets, no match found | 随本仓库 / same as this repository |

**商标 / Trademarks.** 图标文件的 MIT 许可不等于商标授权。各产品名称和标志属于各自公司，这里只用来指明是哪家产品，不表示合作或背书。The MIT licence on the image files is not a trademark licence. Product names and logos belong to their owners and are used here only to identify the products; no affiliation or endorsement is implied.

## 可选依赖 / Optional packages（不在仓库里 / not shipped）

[Pillow](https://pypi.org/project/pillow/)：MIT-CMU。[mcp](https://pypi.org/project/mcp/)：MIT。

## 运行时抓取的来源 / Sources fetched at run time

仓库里不带它们的内容。每个来源都能在 `config.json` 的 `sources` 里关掉。「没找到」是说在看过的页面上没找到写明的许可，不等于可以随便用；抓来的数据只留在自己电脑上，不要转发或商用。

None of their content is shipped. Each one can be switched off under `sources` in `config.json`. "None found" means no stated licence on the pages that were read; it is not permission. Keep collected data on your own computer; do not republish it or use it commercially.

| `sources` | 站点 / Site | 许可或条款 / Licence or terms |
|---|---|---|
| `x`（默认关 / off） | [x.com](https://x.com/en/tos) | 未经书面同意禁止任何形式的抓取，见 README / scraping prohibited without written consent, see README |
| `grok`（默认关 / off） | 用户自备命令 / user-supplied command | 随用户自备的 `x.grok_command`，见 README / depends on your `x.grok_command`, see README |
| `github-hn` | [hn.algolia.com](https://hn.algolia.com/api) | 同 `hn`，公开的 Algolia 搜索接口 / same public Algolia search API as `hn` |
| `github-v2ex` | [v2ex.com](https://www.v2ex.com) | 同 `v2ex`，公开 API（`create` 节点）/ same public API (`create` node) as `v2ex` |
| `ruanyf-weekly` | [ruanyf/weekly](https://github.com/ruanyf/weekly) | 公开 GitHub 仓库（只读原始 Markdown 索引与正文；条款以仓库声明为准）/ public GitHub repo (reads raw Markdown; check repo licence before redistributing) |
| `hellogithub` | [521xueweihan/HelloGitHub](https://github.com/521xueweihan/HelloGitHub) | 同上，公开 GitHub 仓库 / same, public GitHub repo |
| `github-trending-daily` | [github.com/trending](https://github.com/trending?since=daily) | GitHub 公开热榜页（遵守 robots.txt；仅供本机阅读）/ public GitHub Trending page (respects robots.txt; personal local use only) |
| `github-trending-weekly` | [github.com/trending](https://github.com/trending?since=weekly) | 同上 / same |
| `smzdm`（默认关 / off） | [smzdm.com](https://www.smzdm.com) | 页脚写明未经书面许可不得转载；用户协议没能打开 / footer forbids reproduction without written permission; user agreement could not be opened |
| `navnook` | [navnook.com](https://navnook.com) | 页脚写明只供个人学习，禁止商用；提供 RSS / footer: personal study only, no commercial use; offers RSS |
| `aigazz` | [aigazz.com](https://aigazz.com) | [条款](https://aigazz.com/zh/terms)允许个人阅读和内部使用；商用、公开转载、批量再分发要先征得同意 / personal and internal use; commercial use, republication and bulk redistribution need consent |
| `dimeradar` | [dimeradar.com](https://dimeradar.com) | [条款](https://dimeradar.com/terms)（2026-10-30 生效 / effective）禁止影响服务的抓取 / forbids scraping that disrupts the service |
| `tokenpromos` | [tokenpromos.com](https://tokenpromos.com) | 没找到 / none found |
| `tokendianping` | [tokendianping.com](https://tokendianping.com) | 没找到；robots.txt 拦了一批点名的 AI 爬虫 / none found; robots.txt blocks a list of named AI crawlers |
| `pencilai` | [pencilai.top](https://pencilai.top) | 没找到 / none found |
| `aifree` | [aifree.dev](https://aifree.dev) | 没找到 / none found |
| `awesome-free-ai-coding` | [mvalentsev/awesome-free-ai-coding](https://github.com/mvalentsev/awesome-free-ai-coding) | MIT |
| `v2ex` | [v2ex.com](https://www.v2ex.com) | 用公开 API；它的 API 说明鼓励研究和做应用，反对拿内容填充自己的网站 / public API; its notes welcome research and apps and object to filling other sites with its content |
| `hn` | [hn.algolia.com](https://hn.algolia.com/api) | 用公开的 Algolia 搜索接口；没找到许可说明 / public Algolia search API; no licence statement found |
| `opencode-zen` | [opencode.ai](https://opencode.ai) | © Anomaly；没找到 / none found |
| `kiro-changelog` | [kiro.dev](https://kiro.dev) | 官方更新日志；条款没查 / official changelog; terms not checked |
| `github-changelog` | [github.blog](https://github.blog) | 同上 / same |
| `claude-changelog` | [claude.com](https://claude.com) | 同上 / same |
| `codex-changelog` | [developers.openai.com](https://developers.openai.com) | 同上 / same |

页面还会用到 GitHub 的仓库信息（通过 `gh` 或公开接口 `api.github.com`）、仓库预览图和头像，以及 Google 的网站图标服务（`t3.gstatic.com`，没有公开文档，没找到条款），都只缓存在本机。

The page also uses GitHub repository data (through `gh` or the public `api.github.com`), preview images and avatars, and Google's favicon service (`t3.gstatic.com`; undocumented, no terms found). All of these are cached locally only.
