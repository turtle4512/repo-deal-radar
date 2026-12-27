# 参与贡献 / Contributing

欢迎修 bug、修失效的来源、补测试。想加新功能或新来源，先开 issue 说一声。

**动手前**

1. 跑一遍：`python3 server.py --demo` 能打开页面，`python3 -m unittest discover -s tests` 全过。
2. 核心只用 Python 标准库，要能在 3.9 上跑。新增依赖先讨论。

**三条不能退**

- **核对规则只能更严。** 产品、优惠码、链接必须在原文里真有；冒牌站、代充、合租一律不收。改 `fetch_deals.py` 的核对部分，要带上能说明问题的测试。
- **不提交真数据和秘密。** `.env`、登录凭据、抓来的 `data/` 和 `public/*.json` 都不进仓库；测试和截图用编造的账号、仓库和优惠码。
- **不收绕过登录、风控或付费墙的代码。** 新来源要在 `THIRD_PARTY.md` 写明网址和条款，条款不许抓的默认关。

**提交**

一个 PR 只做一件事，写清改之前和改之后各是什么样；动了页面就附前后截图。中英文 README 一起改。提交即表示同意以 MIT 许可发布你的代码。

---

Bug fixes, repairs to broken sources and tests are welcome. For a new feature or source, open an issue first.

- Make sure `python3 server.py --demo` works and `python3 -m unittest discover -s tests` passes. The core stays standard-library only and must run on Python 3.9.
- **The checking rules may only get stricter**: product, code and link must appear in the source text; look-alike sites, resellers and shared accounts are never accepted. Bring a test with any change there.
- **Never commit real data or secrets.** Use invented accounts, repositories and codes in tests and screenshots.
- **No code that gets around logins, bot checks or paywalls.** List a new source and its terms in `THIRD_PARTY.md`; if the terms forbid fetching, it is off by default.
- One topic per PR, describe before and after, add screenshots for page changes, and update both READMEs. By contributing you agree to release your code under the MIT licence.
