#!/usr/bin/env python3
"""README 对照代码：示例接口、配置项、环境变量都真实存在，中英文两份说的是同一套命令。

跑法：python3 tests/test_readme.py
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = "\n".join(p.read_text(encoding="utf-8") for p in ROOT.glob("*.py"))


class TestReadme(unittest.TestCase):
    def setUp(self):
        self.zh = (ROOT / "README.md").read_text(encoding="utf-8")
        self.en = (ROOT / "README.en.md").read_text(encoding="utf-8")

    def test_examples_match_server(self):
        src = (ROOT / "server.py").read_text(encoding="utf-8")
        for md in (self.zh, self.en):
            curls = re.findall(r"^curl .*$", md, re.M)
            self.assertTrue(curls)
            for line in curls:
                m = re.search(r"http://127\.0\.0\.1:8791(/api/[a-z-]+)", line)
                self.assertTrue(m, line)
                self.assertIn(m.group(1), src)

    def test_both_languages_show_the_same_commands(self):
        def commands(md):
            blocks = re.findall(r"```bash\n(.*?)```", md, re.S)
            return [ln.split("#")[0].strip() for b in blocks for ln in b.splitlines() if ln.split("#")[0].strip()]
        self.assertEqual(commands(self.zh), commands(self.en))

    def test_env_example_names_are_read_by_code(self):
        names = re.findall(r"^#?\s?([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M)
        self.assertIn("AI_BASE_URL", names)
        for name in names:
            self.assertIn(f'"{name}"', CODE, name)

    def test_config_sources_match_collectors(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        deals_names = re.findall(r'^    \("([a-z0-9-]+)", collect_', CODE, re.M)
        web_names = re.findall(r'^    \("([a-z0-9-]+)", "[^"]+"\),$', (ROOT / "fetch.py").read_text(encoding="utf-8"), re.M)
        self.assertEqual(len(web_names), 6)
        expected = ["x", "grok", *web_names, *[n for n in deals_names if n != "x"]]
        self.assertEqual(list(cfg["sources"]), expected)
        self.assertIs(cfg["sources"]["x"], False)      # X 默认关：要用的人自己看过风险再开
        self.assertIs(cfg["sources"]["grok"], False)   # Grok 同样默认关
        self.assertEqual(cfg["x"]["command"], [])
        self.assertEqual(cfg["x"]["grok_command"], [])
        for name in web_names:
            self.assertIs(cfg["sources"][name], True, name)
        third_party = (ROOT / "THIRD_PARTY.md").read_text(encoding="utf-8")
        for name in expected:
            self.assertIn(f"`{name}`", third_party)

    def test_repo_name_and_attribution(self):
        for md in (self.zh, self.en):
            self.assertIn("turtle4512/repo-deal-radar", md)
            self.assertIn("turtle4512", md)
            self.assertNotIn("OWNER/REPO", md)
            self.assertNotIn("gh-radar", md)
        lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("turtle4512", lic)
        self.assertNotIn("gh-radar", lic)


if __name__ == "__main__":
    unittest.main()
