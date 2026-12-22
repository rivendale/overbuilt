"""Focused unit tests split from the original tests/test_overbuilt.py."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _helpers import GOOD_TEST, MADE, ROOT, SHOP, WEAK_TEST, commit, repo
from overbuilt import audit_check, break_check, common, init_cmd, old_check, orphans_check, process_check, rules_check, tests_check, words_check  # noqa: E402
from overbuilt.common import DEFAULTS, Fail, load_config  # noqa: E402


class TestsWords(unittest.TestCase):
    def test_words_check_finds_what_a_visitor_did_not_need_and_leaves_plain_copy_alone(self):
        page = ("<html><head><title>x</title><style>p{}</style></head><body><h1>Maps of the coast</h1>"
                "<p>Forty hand-drawn charts from Maine to Georgia.</p><p>Zero trackers. Always verify the data "
                "independently.</p><script>var a = 'Welcome to nothing';</script></body></html>")
        r = words_check.check(page)
        kinds = [f["kind"] for f in r["flagged"]]
        self.assertEqual(sorted(kinds), ["disclaimer", "reassurance nobody asked for"], r["flagged"])
        self.assertEqual(r["words"], 18, "script and style text is not what a visitor reads")

    def test_words_check_catches_draft_notes_and_enforces_local_only(self):
        page = ("<p>Business valuation basics: reference note.</p>"
                "<p>No primary source was opened. Could not verify.</p>"
                "<p>Work in progress.</p><p>Replace the placeholder with your account ID.</p>")
        r = words_check.check(page)
        kinds = [f["kind"] for f in r["flagged"]]
        self.assertIn("draft or note text", kinds)
        self.assertIn("how the page was made", kinds)
        self.assertEqual(len(r["flagged"]), 4, r["flagged"])
        d = Path(tempfile.mkdtemp(prefix="overbuilt-words-"))
        MADE.append(d)
        (d / "ok.html").write_text("<p>Plain copy.</p>")
        (d / "link.html").symlink_to(ROOT / "README.md")
        self.assertIn("Plain copy", words_check.read("ok.html", local_only=True, root=d))
        for bad in ("https://example.com/", "../README.md", str(d / "ok.html"), "link.html"):
            with self.assertRaises(Fail, msg=bad):
                words_check.read(bad, local_only=True, root=d)
        from unittest import mock
        for ssrf_url in ("http://127.0.0.1/", "http://169.254.169.254/latest/", "HTTPS://[::1]/"):
            with self.assertRaisesRegex(Fail, "non-public", msg=ssrf_url):
                words_check.read(ssrf_url)
        with self.assertRaisesRegex(Fail, "percent-encoding|credentials"):
            words_check.read("http://8.8.8.8%2eevil.example/")
        with self.assertRaises(Fail) as cm_cred:
            words_check.read("https://u:pw@example.org/")
        self.assertNotIn("pw", str(cm_cred.exception))
        import urllib.request as _ur
        for rebind_url in ("http://example.org/", "https://example.org/"):
            fake_sock = mock.MagicMock()
            fake_sock.getpeername.return_value = ("127.0.0.1", 443)
            with mock.patch.object(common, "validate_url", side_effect=lambda u, **kw: u), \
                 mock.patch.object(_ur, "getproxies", return_value={}), \
                 mock.patch("socket.create_connection", return_value=fake_sock):
                with self.assertRaisesRegex(ValueError, "non-public", msg=rebind_url):
                    common.open_url(_ur.Request(rebind_url), timeout=1)
            fake_sock.close.assert_called_once()
        with mock.patch.object(words_check, "_open_url") as m_open:
            resp = mock.MagicMock()
            resp.read.return_value = b"x" * (words_check._MAX_BODY_BYTES + 1)
            m_open.return_value.__enter__.return_value = resp
            with self.assertRaises(Fail) as cm:
                words_check.read("https://u:pw@example.org/")
            self.assertNotIn("pw", str(cm.exception))
            self.assertIn("<redacted>", str(cm.exception))
        with mock.patch.object(words_check, "_open_url", side_effect=OSError("fail https://u:p/w@example.org/")):
            with self.assertRaises(Fail) as cm:
                words_check.read("https://u:p/w@example.org/")
            self.assertNotIn("p/w", str(cm.exception))

    def test_words_check_honours_never_flag_list_as_data(self):
        import os
        page = "<p>Not investment\nadvice. zero trackers.</p><p>Member FDIC. Welcome to our site.</p>"
        both = words_check.check(page)
        self.assertEqual(len(both["flagged"]), 3, both["flagged"])
        kept = words_check.check(page, never_flag=["not  investment   advice", "member fdic"])
        self.assertEqual([f["sentence"] for f in kept["flagged"]], ["zero trackers.", "Welcome to our site."])
        self.assertEqual(kept["skipped"], 2)
        self.assertNotIn("Not investment", kept["text"])
        self.assertIn("zero trackers.", kept["text"])
        self.assertIn("2 skipped by never-flag", words_check.render("p.html", kept))
        d = Path(tempfile.mkdtemp(prefix="overbuilt-neverflag-"))
        MADE.append(d)
        (d / "page.html").write_text(page)
        (d / ".overbuilt.toml").write_text('words_never_flag = ["Not investment advice", "Member FDIC"]\n')
        cli = subprocess.run([sys.executable, "-m", "overbuilt", "words", "--json", "page.html"],
                             cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)},
                             capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        data = json.loads(cli.stdout)["page.html"]
        self.assertEqual([f["sentence"] for f in data["flagged"]], ["zero trackers.", "Welcome to our site."])
        self.assertEqual(data["skipped"], 2)
        echo_cmd = f'{sys.executable} -c "import sys; print(sys.stdin.read())"'
        judged = words_check.judge(kept["text"], echo_cmd)
        self.assertNotIn("Not investment", judged)
        self.assertIn("zero trackers.", judged)
        plain_judge = words_check.judge(both["text"], echo_cmd)
        self.assertIn("Not investment advice.", plain_judge)

    def test_words_check_reports_needs_browser_for_script_drawn_pages(self):
        import os
        spa = '<!doctype html><html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        r = words_check.check(spa)
        self.assertTrue(r["needs_browser"])
        out = words_check.render("spa.html", r)
        self.assertIn("cannot check", out)
        self.assertNotIn("nothing flagged", out)
        plain = words_check.check("<!-- <script src='/x.js'></script> --><p>Short plain note.</p>")
        self.assertFalse(plain["needs_browser"])
        self.assertIn("nothing flagged", words_check.render("note.html", plain))
        rich = words_check.check("<p>" + " ".join(["word"] * 25) + "</p><script src='/a.js'></script>")
        self.assertFalse(rich["needs_browser"])
        custom = words_check.check("<script-box></script-box>")
        self.assertFalse(custom["needs_browser"])
        unclosed_comments = words_check.check('<script>const x="' + '<!--' * 20000 + '";</script>')
        self.assertTrue(unclosed_comments["needs_browser"])
        d = Path(tempfile.mkdtemp(prefix="overbuilt-spa-"))
        MADE.append(d)
        (d / "spa.html").write_text(spa)
        cli = subprocess.run([sys.executable, "-m", "overbuilt", "words", "--strict", "--judge", f"{sys.executable} -c 'raise SystemExit(9)'", "spa.html"],
                             cwd=d, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
        self.assertEqual(cli.returncode, 1, cli.stderr)
        self.assertIn("cannot check", cli.stdout)

    def test_words_parser_handles_edge_case_html_and_unclosed_comments(self):
        cases = [
            ("<script>bad</script ><p>Spaced end.</p>", ["Spaced end."]),
            ("<script>bad</script\n><p>Newline end.</p>", ["Newline end."]),
            ("<svg width='1' /><p>Keep me.</p><svg><path d='M0 0'/></svg>", ["Keep me."]),
            ("<svg/><p>Keep A.</p></svg><p>Keep B.</p>", ["Keep A.", "Keep B."]),
            ("<script data-base=/app/>var x=1;</script><p>Slash attr.</p>", ["Slash attr."]),
            ('<svg aria-label="a > b" /><p>Quoted gt.</p>', ["Quoted gt."]),
            ("<!-- <svg> --><p>After comment.</p><svg><circle r='1'/></svg>", ["After comment."]),
            ("<!--><p>Short one.</p><!---><p>Short two.</p>", ["Short one.", "Short two."]),
            ("<!---><p>TODO</p><!-- later -->", ["TODO"]),
            ("<div><pre>TODO&#10;No tracking</pre></div>", ["TODO", "No tracking"]),
            ("<body>No\ntracking<iframe><p></p></iframe></body>", ["No tracking"]),
            ("<span>We do not\ntrack you.</span>", ["We do not track you."]),
            ("<template><svg><foreignObject>TODO</foreignObject></svg></template><p>Visible.</p>", ["Visible."]),
            ("<textarea/>No&#32;tracking</textarea>", ["No tracking"]),
            ("<p>Hi</p></", ["Hi", "</"]),
            ("<html><head><title>T</title><body><p>Omitted head close.</p></body></html>", ["Omitted head close."]),
            ("<head><title>T</title><p>Omitted body too.</p>", ["Omitted body too."]),
            ("<head><title>T</title>Bare text after head.", ["Bare text after head."]),
            ("<script/>var x = '<script>';</script><p>After self-closed script.</p>", ["After self-closed script."]),
            ("<noscript><script></noscript><p>TODO</p>", ["TODO"]),
            ("<p>Hi</p><![CDATA[><p>TODO</p>", ["Hi", "TODO"]),
            ("x<y and TODO", ["x<y and TODO"]),
            ("a <! and TODO", ["a <!", "and TODO"]),
            ("<p>Hi</p><! TODO", ["Hi", "<!", "TODO"]),
            ("<p>Hi</p><? TODO", ["Hi", "<?", "TODO"]),
            ("<p>Hi</p>1 <", ["Hi", "1 <"]),
            ("<p>&lt;script&gt; literal &amp; safe.</p>", ["<script> literal & safe."]),
        ]
        for raw, want in cases:
            self.assertEqual(words_check.sentences(words_check.visible_text(raw)), want, raw)
        # Plain prose with <! and HTML <title>&lt;script&gt;</title> stay checkable
        plain_bang = words_check.check("a <! and TODO")
        self.assertFalse(plain_bang["needs_browser"])
        self.assertEqual(len(plain_bang["flagged"]), 1)
        self.assertFalse(words_check.check("<title>&lt;script&gt;</title><p>Hi</p>")["needs_browser"])
        self.assertFalse(words_check.check("<iframe><ſcript></iframe>")["needs_browser"])
        # Foreign-content allowlist refuses non-icon <svg> and non-empty <math> loudly
        for foreign in (
            "<svg><p>Breakout</p></svg>", "<svg><text>Chart</text></svg>",
            "<svg><svg></svg></svg>", "<svg><![cdata[x]]></svg>",
            '<svg><foreignObject width="0" height="0"><p>TODO</p></foreignObject></svg>',
            "<svg>stray text</svg>", "<svg><style><p>TODO</p></style></svg>",
            "<svg><fence/></svg>", "<svg><desc><style/>TODO</desc></svg>",
            "<svg></br><desc>TODO</desc></svg >", "<svg></p><desc>TODO</desc></svg>",
            "<svg></desc><desc>TODO</desc></svg>",
            "<math><mtext>2+2</mtext></math>", "<math><!--x--></math>",
            "<math><script/></math><p>TODO</p>",
            "<body><script>document.body.append(1);/*<!--<script></script >TODO*/</script>",
            "<span><template shadowrootmode=open>TODO</template ></span>",
            "<plaintext/><svg><desc>TODO</desc></svg >",
            "<plaintext>TODO",
        ):
            self.assertTrue(words_check.check(foreign)["needs_browser"], foreign)
        # Icon <svg> with allowlisted drawing tags + title/desc/style stays checkable
        icon = '<svg><title>Icon</title><defs><linearGradient><stop/></linearGradient></defs><g><path d="M0 0"/></g></svg><p>Clean.</p>'
        self.assertFalse(words_check.check(icon)["needs_browser"])
        self.assertEqual(words_check.sentences(words_check.visible_text(icon)), ["Clean."])
        # Unfinished tag/CDATA tails keep findings where visible and set needs_browser=True
        tail_tag = words_check.check("<p>Hi</p>x<y and TODO")
        self.assertTrue(tail_tag["needs_browser"] and len(tail_tag["flagged"]) == 1)
        ta_self = words_check.check("<textarea/><!-- TODO -->")
        self.assertTrue(ta_self["needs_browser"] and len(ta_self["flagged"]) == 1)
        self.assertTrue(words_check.check("<p>Before.</p><div class='unclosed'")["needs_browser"])
        self.assertTrue(words_check.check("<math><mtext><![CDATA[unclosed")["needs_browser"])
        # Oversized numeric charrefs in attributes and text must not raise ValueError
        for big in ('<a title="&#' + '1' * 4301 + ';">TODO</a>', '&#' + '1' * 4301 + '; TODO'):
            r = words_check.check(big)
            self.assertEqual(len(r["flagged"]), 1, big)
        # Rule 1 (refuse at EOF) & Rule 2 (scripts at any depth, including raw-text noscript, + iframe/noframes skipped)
        self.assertTrue(words_check.check('<svg><script href="x"/></svg>')["needs_browser"])
        self.assertTrue(words_check.check("<noscript><script src=x></script></noscript>")["needs_browser"])
        self.assertTrue(words_check.check("<script src=x></script><iframe>" + "<img> " * 20 + "</iframe>")["needs_browser"])
        self.assertTrue(words_check.check("<script src=x></script><textarea/>" + " &nbsp;" * 20 + "</textarea>")["needs_browser"])
        unclosed = words_check.check("<p>" + "word " * 25 + "TODO.</p><svg><path><p>prose</p>")
        self.assertTrue(unclosed["needs_browser"] and len(unclosed["flagged"]) == 1)
        self.assertIn("TODO.", words_check.render("u.html", unclosed))
        self.assertTrue(words_check.check("<p>" + "word " * 25 + "</p><textarea>unclosed")["needs_browser"])
        self.assertTrue(words_check.check("<script>TODO")["needs_browser"])
        self.assertTrue(words_check.check("<template/>TODO")["needs_browser"])
        self.assertTrue(words_check.check("<title/>TODO")["needs_browser"])
        # Forced parser ValueError falls back to needs_browser=True without crashing
        orig_feed = words_check._VisibleTextParser.feed
        try:
            words_check._VisibleTextParser.feed = lambda self, data: (_ for _ in ()).throw(ValueError("boom"))
            self.assertTrue(words_check.check("<p>Safe.</p>")["needs_browser"])
        finally:
            words_check._VisibleTextParser.feed = orig_feed
        # Non-ASCII lookalike (<ſcript>) never folds to <script>; unclosed comments & deep unmatched tags stay linear
        folded = words_check.check("<ſcript>alert(1)</ſcript><p>Visible.</p>")
        self.assertFalse(folded["needs_browser"])
        self.assertIn("Visible.", folded["text"])
        many = words_check.check("<p>Before.</p>" + "<!--" * 20000)
        self.assertEqual(words_check.sentences(many["text"]), ["Before."])
        self.assertFalse(many["needs_browser"])
        deep = words_check.check("<template>" * 4000 + "</p>" * 4000)
        self.assertEqual(deep["words"], 0)
        self.assertTrue(deep["needs_browser"])
        # Non-pre end tags or table start tags inside <pre> refuse loudly (needs_browser=True) instead of guessing
        for bad_pre in (
            "<div><pre>x</div><p>No\ntracking.</p>",
            "<pre><td></pre>No\ntracking.",
            "<table><tr><td><pre>x</tfoot>Text\nAt a glance: hours",
            "<body><pre>x</body>Text\nAt a glance: hours",
            "<pre><colgroup>",
        ):
            self.assertTrue(words_check.check(bad_pre)["needs_browser"], bad_pre)
        for ok_pre, want_pre in (
            ("<pre><code>a\nb</code></pre>", ["a", "b"]),
            ("<pre><span>a</span>\nb</pre>", ["a", "b"]),
            ("<pre><button>Copy</button><code>x</code></pre>", ["Copy", "x"]),
        ):
            r_pre = words_check.check(ok_pre)
            self.assertFalse(r_pre["needs_browser"], ok_pre)
            self.assertEqual(words_check.sentences(r_pre["text"]), want_pre, ok_pre)
        # Unfinished end tags at EOF are incomplete and not prose (including plain-text fallback path)
        for bad_end in ('<script src=app.js></script></p title="' + "abc " * 25 + '"', '</p title="No tracking.'):
            r_end = words_check.check(bad_end)
            self.assertTrue(r_end["needs_browser"] and r_end["incomplete"] and r_end["words"] == 0, bad_end)
        self.assertEqual(len(words_check.check("<p>Intro</p><noscript><textarea></noscript></!No tracking.")["flagged"]), 1)
        # Timing-independent O(1) lookup proof for skip_stack
        class _CountedList(list):
            ops = 0
            def __getitem__(self, k):
                res = super().__getitem__(k)
                self.ops += len(res) if isinstance(k, slice) else 1
                return res
            def __contains__(self, x): self.ops += len(self); return super().__contains__(x)
            def __iter__(self):
                for x in super().__iter__(): self.ops += 1; yield x
            def __reversed__(self):
                for x in super().__reversed__(): self.ops += 1; yield x
            def index(self, *a): self.ops += len(self); return super().index(*a)
            def count(self, x): self.ops += len(self); return super().count(x)
        p_lin = words_check._VisibleTextParser()
        p_lin.skip_stack = _CountedList()
        p_lin.feed("<template>" * 200 + "</p>" * 200 + "</template>" * 200)
        p_lin.close()
        self.assertEqual(len(p_lin.skip_stack), 0)
        self.assertLess(p_lin.skip_stack.ops, 1000, f"expected linear ops, got {p_lin.skip_stack.ops}")

    def test_words_our_process_context(self):
        # #25 (items 1-2): bare "our process" in nav labels and service descriptions stays unflagged; page-making prose is caught
        nav_page = ('<nav><a href="/">Home</a> <a href="/process">Our process</a> <a href="/team">Meet the Team</a></nav>'
                    '<p>Explore the framework that drives our process.</p>')
        self.assertEqual(words_check.check(nav_page)["flagged"], [])
        self.assertEqual(len(words_check.check("<p>Read our editorial process before publishing.</p>")["flagged"]), 1)
        self.assertEqual(len(words_check.check("<p>Our methodology explains how we select sources.</p>")["flagged"]), 1)

    def test_words_flags_self_narrating_presentation_copy(self):
        # #31: presentation-bound style narration is flagged; ordinary prose passes
        meta = words_check.check(
            "<p>Grouped into 3 plain-English tiers.</p>"
            "<p>A plain-language guide.</p>"
            "<p>At-a-glance results.</p>"
            "<h2>Revenue at a glance</h2>"
            "<p>See key metrics at a glance.</p>"
            "<p>Easy-to-scan charts.</p>"
        )
        self.assertEqual(len(meta["flagged"]), 6, meta["flagged"])
        clean = words_check.check(
            "<p>FY2027 revenue growth by valuation tier.</p>"
            "<p>The barcode is easy to scan.</p>"
            "<p>Spotted the error at a glance.</p>"
            "<p>At a glance, I knew the tire was flat.</p>"
            "<p>She could see the damage at a glance.</p>"
            "<p>Check each patient's status at a glance.</p>"
            "<p>The law requires a plain-English contract.</p>"
            "<p>Request a lease in plain English.</p>"
        )
        self.assertEqual(clean["flagged"], [])

    def test_words_issue35_aria_menus_pre_tags_and_narrowed_phrases(self):
        # ARIA menubar splits plain <a> children and role="menu" splits role="menuitem"; closing unwinds cleanly.
        menubar = (
            '<div role="menubar"><span><a href="/process">Our process</a>'
            '<a href="/team">Meet the team</a></span></div>'
            '<p>First part <a href="/c">and second part</a>.</p>'
        )
        sents = words_check.sentences(words_check.visible_text(menubar))
        self.assertEqual(sents, ["Our process", "Meet the team", "First part and second part ."])
        menu = '<div role="menu"><span role="menuitem">Alpha</span> following text.<span role="menuitem">Beta</span></div>'
        self.assertEqual(words_check.sentences(words_check.visible_text(menu)), ["Alpha", "following text.", "Beta"])
        # Same-tag inner elements do not prematurely close an outer ARIA menu container.
        nested_menu = '<div role="menu"><div><a>First</a></div><div><a>Second</a><a>Third</a></div></div>'
        self.assertEqual(words_check.sentences(words_check.visible_text(nested_menu)), ["First", "Second", "Third"])
        # Void element with role="menubar" does not leak onto later paragraphs.
        void_leak = '<input role="menubar"><p>Keep <a href="/a">inline link</a> together.</p>'
        self.assertEqual(words_check.sentences(words_check.visible_text(void_leak)), ["Keep inline link together."])
        # All three #32 prose-in-nav shapes remain flagged.
        for nav_bad in (
            '<nav><p><a href="/a">This page</a> <a href="/b">is a work in progress.</a></p></nav>',
            '<nav><a href="/a">Click here</a> <a href="/b">to read our editorial process.</a></nav>',
            '<nav><h2>Note</h2><a href="/a">This site</a> <a href="/b">has zero trackers.</a></nav>',
        ):
            self.assertEqual(len(words_check.check(nav_bad)["flagged"]), 1, nav_bad)
        # Image-only link does not eat following prose sentence.
        img_nav = '<nav><a href="/x"><img alt=""></a> Welcome to our site.</nav>'
        self.assertEqual([f["sentence"] for f in words_check.check(img_nav)["flagged"]], ["Welcome to our site."])
        # Narrowed plain-language / at a glance false positives stay unflagged.
        self.assertEqual(words_check.check("<p>The law requires a plain-language summary of benefits.</p>")["flagged"], [])
        self.assertEqual(words_check.check("<p>The coach reviewed the scores at a glance.</p>")["flagged"], [])
        # <option>, <textarea> inside <pre> and <button><pre>x</button> stay checkable.
        for ok_pre in ("<pre><select><option>A</option></select></pre>", "<pre><textarea>abc</textarea></pre>"):
            self.assertFalse(words_check.check(ok_pre)["needs_browser"], ok_pre)
        btn_pre = words_check.check("<button><pre>x</button>No\ntracking.")
        self.assertFalse(btn_pre["needs_browser"])
        self.assertEqual(len(btn_pre["flagged"]), 1, btn_pre)



if __name__ == "__main__":
    unittest.main()
