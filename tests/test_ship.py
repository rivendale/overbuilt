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


class TestsShip(unittest.TestCase):
    def test_ship_check_clean_and_planted_defects(self):
        from unittest import mock
        from overbuilt import ship_check
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "og.jpg").write_bytes(b"\xff\xd8\xff")
            clean = (
                "<!doctype html><head><title>Demo</title>"
                '<meta name="description" content="Demo app">'
                '<meta property="og:image" content="og.jpg"></head>'
                '<body><a href="/privacy">Privacy</a><a href="/tos">Terms</a>'
                '<a href="mailto:team@example.com">Email</a></body>'
            )
            ok = ship_check.check_html(
                clean,
                base_dir=root,
                headers={"Strict-Transport-Security": "max-age=31536000", "X-Content-Type-Options": "nosniff"},
            )
            self.assertEqual(ok["flags"], [])
            bad_html = "<html><body>Traceback (most recent call last): boom sk_live_1234567890abcdef</body></html>"
            bad = ship_check.check_html(
                bad_html,
                base_dir=root,
                headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Credentials": "true"},
            )
            flagged_text = "\n".join(bad["flags"])
            for needle in ("title:", "description:", "og_image:", "privacy_link:", "terms_link:", "contact_link:", "no_stack_trace:", "no_secrets:", "cors:", "nosniff:"):
                self.assertIn(needle, flagged_text)
            self.assertNotIn("sk_live_1234567890abcdef", flagged_text)
            # Codex & Claude #54 regression cases: mocked network, SVG/math/template, href bypass,
            # duplicate/malformed headers, SSRF/redirects, symlinks, null-byte og:image, filename redaction.
            from email.message import Message
            from overbuilt.common import Fail
            edge_html = (
                '<meta name="description" content="Demo">'
                '<meta property="og:image" content="og.jpg">'
                '<body><math></svg><title>Logo</title></math>'
                '<template><title>Tpl</title><a href="/privacy">Privacy</a></template>'
                '<noscript><title>Nos</title></noscript>'
                '<a>Privacy Terms Contact</a>'
                '<a href="java&#x09;script:alert(1)">Privacy</a>'
                '<a href="javascript:alert(1)" href="/tos">Terms</a></body>'
            )
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.status = 204
                resp.headers = {}
                edge = ship_check.check_html(
                    edge_html,
                    base_url="https://example.org/",
                    headers={"Strict-Transport-Security": "max-age=0", "X-Content-Type-Options": "nosniff"},
                )
                edge_flags = "\n".join(edge["flags"])
                for needle in ("title:", "og_image:", "privacy_link:", "terms_link:", "contact_link:", "hsts:"):
                    self.assertIn(needle, edge_flags)
                malformed = ship_check.check_html(edge_html.replace("og.jpg", "https://[bad"), base_url="https://example.org/")
                self.assertIn("og_image: og:image URL is malformed", "\n".join(malformed["flags"]))
                resp.status = 200
                resp.headers = {"Content-Type": "image/svg+xml"}
                svg_og = ship_check.check_html(clean, base_url="https://example.org/")
                self.assertIn("og_image:", "\n".join(svg_og["flags"]))
                resp.headers = {"Content-Type": "image/jpeg"}
                for bad_hsts in (
                    "s-max-age=60",
                    "max-age=60; max-age=0",
                    "max-age=60; max-age=31536000",
                    f"max-age={'9' * 4500}; max-age=0",
                ):
                    h = ship_check.check_html(clean, base_url="https://example.org/", headers={"Strict-Transport-Security": bad_hsts, "X-Content-Type-Options": "nosniff"})
                    self.assertFalse(next(c for c in h["checks"] if c["check"] == "hsts")["ok"], bad_hsts)
                for ok_hsts in (f"max-age={'9' * 4500}", 'max-age="31536000"'):
                    h = ship_check.check_html(clean, base_url="https://example.org/", headers={"Strict-Transport-Security": ok_hsts, "X-Content-Type-Options": "nosniff"})
                    self.assertTrue(next(c for c in h["checks"] if c["check"] == "hsts")["ok"], ok_hsts)
                # Duplicate mixed-case and HTTPMessage headers must not overwrite earlier bad values.
                dup_msg = Message()
                dup_msg.add_header("Strict-Transport-Security", "max-age=0")
                dup_msg.add_header("Strict-Transport-Security", "max-age=31536000")
                dup_msg.add_header("X-Content-Type-Options", "bad")
                dup_msg.add_header("X-Content-Type-Options", "nosniff")
                dup_msg.add_header("Access-Control-Allow-Origin", "*")
                dup_msg.add_header("Access-Control-Allow-Credentials", "true")
                dup = ship_check.check_html(clean, base_url="https://example.org/", headers=dup_msg)
                dup_map = {c["check"]: c["ok"] for c in dup["checks"]}
                self.assertFalse(dup_map["hsts"])
                self.assertFalse(dup_map["nosniff"])
                self.assertFalse(dup_map["cors"])
                mixed = ship_check.check_html(
                    clean,
                    base_url="https://example.org/",
                    headers={"strict-transport-security": "max-age=0", "Strict-Transport-Security": "max-age=31536000"},
                )
                self.assertFalse(next(c for c in mixed["checks"] if c["check"] == "hsts")["ok"])
                # HTTPS -> HTTP downgrade must fail HSTS.
                down = ship_check.check_html(
                    clean,
                    requested_url="https://example.org/",
                    base_url="http://example.org/",
                    headers={"X-Content-Type-Options": "nosniff"},
                )
                self.assertFalse(next(c for c in down["checks"] if c["check"] == "hsts")["ok"])

            # Unclosed <a> flushes, protocol-relative og:image passes local mode, null byte doesn't crash.
            unclosed = ship_check.check_html(
                '<title>T</title><meta name="description" content="D"><meta property="og:image" content="//cdn.example.com/og.png">'
                '<a href="/privacy">Privacy<a href="/tos">Terms</a><a href="mailto:a@b.c">C</a>',
                base_dir=root,
            )
            self.assertEqual(unclosed["flags"], [])
            null_og = ship_check.check_html(clean.replace("og.jpg", "og.jpg\x00.png"), base_dir=root)
            self.assertIn("og_image:", "\n".join(null_og["flags"]))

            # Hidden container links must not pass visible-link checks.
            hidden_html = (
                '<title>T</title><meta name="description" content="D">'
                '<meta property="og:image" content="//cdn.example.com/og.png">'
                '<div hidden><a href="/privacy">Privacy Terms Contact</a></div>'
                '<span aria-hidden="true"><a href="/tos">Terms</a></span>'
                '<p style="display: none"><a href="mailto:a@b.c">Contact</a></p>'
            )
            hidden_res = ship_check.check_html(hidden_html, base_dir=root)
            hidden_flags = "\n".join(hidden_res["flags"])
            for needle in ("privacy_link:", "terms_link:", "contact_link:"):
                self.assertIn(needle, hidden_flags)

            # Secrets in <title> and og:image must be redacted across full JSON and rendered output.
            sec_title = "sk_live_title1234567890ab"
            sec_og = "sk_live_ogimg1234567890ab.jpg"
            sec_res = ship_check.check_html(
                f"<title>{sec_title}</title><meta name='description' content='D'><meta property='og:image' content='{sec_og}'>",
                base_dir=root,
            )
            rendered_sec = ship_check.render({"target": str(root), **sec_res})
            json_sec = json.dumps(sec_res)
            self.assertNotIn(sec_title, json_sec)
            self.assertNotIn(sec_og, json_sec)
            self.assertNotIn(sec_title, rendered_sec)
            self.assertNotIn(sec_og, rendered_sec)

            # Malformed duplicate HSTS directive fails.
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.status = 200
                resp.headers = {"Content-Type": "image/jpeg"}
                bad_dup_hsts = ship_check.check_html(
                    clean,
                    base_url="https://example.org/",
                    headers={"Strict-Transport-Security": "max-age=60; max-age=bad", "X-Content-Type-Options": "nosniff"},
                )
                self.assertFalse(next(c for c in bad_dup_hsts["checks"] if c["check"] == "hsts")["ok"])

            # Incomplete JS scan (>40 files or >2MB) must flag no_secrets instead of reporting clean.
            with tempfile.TemporaryDirectory() as td_cap:
                cap_root = Path(td_cap)
                (cap_root / "og.jpg").write_bytes(b"\xff\xd8\xff")
                (cap_root / "index.html").write_text(clean)
                for i in range(41):
                    (cap_root / f"f{i:02d}.js").write_text("console.log(1)")
                cap_res = ship_check.run(str(cap_root))
                no_sec = next(c for c in cap_res["checks"] if c["check"] == "no_secrets")
                self.assertFalse(no_sec["ok"])
                self.assertIn("incomplete JS scan", no_sec["detail"])
            with tempfile.TemporaryDirectory() as td_big:
                big_root = Path(td_big)
                (big_root / "og.jpg").write_bytes(b"\xff\xd8\xff")
                (big_root / "index.html").write_text(clean)
                (big_root / "huge.js").write_bytes(b"a" * (ship_check._MAX_BODY_BYTES + 1))
                big_res = ship_check.run(str(big_root))
                big_no_sec = next(c for c in big_res["checks"] if c["check"] == "no_secrets")
                self.assertFalse(big_no_sec["ok"])
                self.assertIn("incomplete JS scan", big_no_sec["detail"])

            # Secret-bearing URL target must be redacted in success JSON/render and Fail/CLI stderr.
            from contextlib import redirect_stderr
            import io
            from overbuilt import cli
            secret_tok = "sk_live_target1234567890"
            secret_url = f"https://example.org/?k={secret_tok}"
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.status = 200
                resp.geturl.return_value = secret_url
                resp.headers = Message()
                resp.headers.add_header("Content-Type", "text/html; charset=utf-8")
                resp.headers.add_header("Strict-Transport-Security", "max-age=31536000")
                resp.headers.add_header("X-Content-Type-Options", "nosniff")
                resp.read.return_value = clean.encode("utf-8")
                succ_res = ship_check.run(secret_url)
            self.assertNotIn(secret_tok, json.dumps(succ_res))
            self.assertNotIn(secret_tok, ship_check.render(succ_res))
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.read.return_value = b"x" * (ship_check._MAX_BODY_BYTES + 1)
                with self.assertRaises(Fail) as cm_big:
                    ship_check.run(secret_url)
                self.assertNotIn(secret_tok, str(cm_big.exception))
            with mock.patch.object(ship_check, "_open_url", side_effect=OSError(f"boom {secret_tok}")):
                with self.assertRaises(Fail) as cm_err:
                    ship_check.run(secret_url)
                self.assertNotIn(secret_tok, str(cm_err.exception))
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc = cli.main(["ship", "--json", secret_url])
                self.assertEqual(rc, 2)
                self.assertNotIn(secret_tok, err_buf.getvalue())

            # SSRF / redirect guard blocks non-public IPs and ftp:// redirects.
            for bad_url in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://[::ffff:127.0.0.1]/", "ftp://example.org/x"):
                with self.assertRaises(ValueError):
                    ship_check._validate_url(bad_url)
            handler = ship_check._SafeRedirectHandler(allow_origin=("https", "example.org", 443))
            with self.assertRaises(ValueError):
                handler.redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/")

            # Directory run(): skips symlinks, redacts secret-shaped JS filenames, caps HTTP body size.
            outside = root.parent / f"{root.name}-outside.js"
            outside.write_text("sk_live_outside1234567890")
            try:
                (root / "index.html").write_text(clean)
                (root / "link.js").symlink_to(outside)
                (root / "sk_live_1234567890abcdef.js").write_text("sk_live_9876543210fedcba")
                dir_res = ship_check.run(str(root))
                dir_flags = "\n".join(dir_res["flags"])
                self.assertIn("no_secrets:", dir_flags)
                self.assertNotIn("sk_live_1234567890abcdef", dir_flags)
                self.assertNotIn("link.js", dir_flags)
            finally:
                outside.unlink(missing_ok=True)
            with mock.patch.object(ship_check, "_open_url") as m_open:
                resp = m_open.return_value.__enter__.return_value
                resp.read.return_value = b"x" * (ship_check._MAX_BODY_BYTES + 1)
                with self.assertRaises(Fail):
                    ship_check.run("HTTPS://example.org/")



if __name__ == "__main__":
    unittest.main()
