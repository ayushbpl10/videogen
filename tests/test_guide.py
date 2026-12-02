import re
import sys

import pytest

from videogen import cli, dashboard, mdrender


def test_inline_escapes_html_and_filters_links():
    out = mdrender.inline('<script>x</script> **bold** `a <b> **c**` [ok](https://x.y/a?b=1&c=2) [bad](javascript:alert(1)) [loc](#sec)')
    assert "<script>" not in out and "&lt;script&gt;" in out and "<b>bold</b>" in out
    assert "<code>a &lt;b&gt; **c**</code>" in out                                      # code spans stay literal
    assert 'href="https://x.y/a?b=1&amp;c=2"' in out and 'href="#sec"' in out
    assert "javascript:" not in out and ">bad<" not in out and "bad" in out              # unsafe scheme: label only
    assert "%22" in mdrender.inline('[q](https://x/"onmouseover=1)')


def test_render_blocks_toc_and_anchors():
    md = "# Title\n\n## 1. First part\ntext line one\ntext line two\n\n### Sub\n- a\n- **b**\n\n1. one\n2. two\n\n" \
         "| A | B |\n|---|---|\n| `x` | y <z> |\n\n```bash\necho \"<hi>\"\n```\n\n## Second part\nend"
    html_out, toc = mdrender.render(md)
    assert toc == [("1. First part", "1-first-part"), ("Second part", "second-part")]
    assert '<h1 id="title">' in html_out and '<h3 id="sub">' in html_out and 'id="1-first-part"' in html_out
    assert "<p>text line one text line two</p>" in html_out and "<ul><li>a</li><li><b>b</b></li></ul>" in html_out
    assert "<ol><li>one</li><li>two</li></ol>" in html_out
    assert "<th>A</th>" in html_out and "<td><code>x</code></td><td>y &lt;z&gt;</td>" in html_out
    assert "<pre><code>echo &quot;&lt;hi&gt;&quot;</code></pre>" in html_out
    assert mdrender.render("") == ("", []) and mdrender.slug("A  B!") == "a-b"
    assert mdrender.render("```\nunterminated")[0].startswith("<pre>")


def test_odd_lines_always_make_progress():
    out, _ = mdrender.render("| not a table |\nplain")
    assert "<table" not in out and "not a table" in out
    assert mdrender.render("# \n#\n- \n```")[0]                              # headings without text, empty items
    assert "<p>" in mdrender.render("|x|")[0]


def test_guide_tab_renders_the_real_guide(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    page = dashboard.render_page("guide", dashboard.collect())
    assert 'class="on">Guide</a>' in page and "<aside>" in page and "<article>" in page
    for section in ("What it does", "Quick start", "Credentials", "Troubleshooting", "The dashboard"):
        assert section in page
    assert "<script>" not in page.split("<article>")[1].replace("<script>setTimeout", "")


def test_guide_missing_file_degrades(monkeypatch, tmp_path):
    monkeypatch.setattr(dashboard, "GUIDE_PATH", tmp_path / "nope.md")
    assert "GUIDE.md is missing" in dashboard.page_guide({})


def test_guide_stays_in_sync_with_the_product():
    text = dashboard.GUIDE_PATH.read_text(encoding="utf-8")
    for tab_name in (t for _, t in dashboard.PAGES):
        assert re.search(rf"\*\*{tab_name}\*\*", text), f"guide does not describe the {tab_name} tab"
    commands = {"serve", "run", "list", "stats", "check", "auth-youtube", "dashboard", "release"}
    sys.argv = ["videogen", "list"]
    import argparse
    seen = set()
    orig = argparse.ArgumentParser.add_subparsers
    argparse.ArgumentParser.add_subparsers = lambda self, **k: (lambda sp: (seen.update(["x"]), sp)[1])(orig(self, **k))
    try:
        import unittest.mock as um
        with um.patch.object(cli, "cmd_list", lambda a: None):
            cli.main()
    finally:
        argparse.ArgumentParser.add_subparsers = orig
    for c in commands:
        assert f"`{c}`" in text, f"guide does not document the {c} command"
    from videogen import settings
    for s in settings.SPEC:
        assert s.group in ("Schedule", "Uploads", "Generation", "Visuals", "Safety")
    assert "settings.json" in text and "DASHBOARD_TOKEN" in text and "auth-youtube" in text
