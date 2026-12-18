"""Sentences on a public page that a visitor did not need.

Rule-based, so it runs anywhere with no key and no model. It catches the common
kinds, not every case: use --judge to add a model's read when one is at hand.
"""
from __future__ import annotations

import html
import http.client
import re
import shlex
import subprocess
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from .common import Fail, safe_text

KINDS = {
    "reassurance nobody asked for": [
        r"\b(zero|no) (trackers?|tracking|ads|cookies|analytics|telemetry)\b", r"\bstrict csp\b",
        r"\bwe (do not|don't|never) (collect|track|sell|store|share)\b", r"\bprivacy[- ](first|friendly|respecting)\b",
        r"\b100% (free|safe|secure|private)\b", r"\bno (sign[- ]?up|account|login) (required|needed)\b",
    ],
    "disclaimer": [
        r"\b(always|please) (verify|check|confirm|consult|do your own)\b", r"\bfor (informational|educational) purposes\b",
        r"\bnot (financial|legal|medical|investment|professional) advice\b", r"\b(may|might|could) (not )?be (in)?accurate\b",
        r"\bno (warranty|guarantee)\b", r"\bat your own risk\b", r"\bdo your own research\b",
        r"\bsubject to change\b", r"\bnot affiliated with\b",
    ],
    "how the page was made": [
        r"\b(vetted|verified|reviewed|curated|checked|audited|handpicked|hand-picked) (for|by|against|and)\b",
        r"\b(last|recently) (checked|verified|reviewed|updated|refreshed)\b", r"\b(generated|written|built|made) (by|with) (an? )?(ai|llm|claude|gpt|gemini)\b",
        r"\bai[- ]generated\b",
        r"\bour (?:review|editorial|curation|selection|fact[- ]checking) (?:process|methodology|pipeline)\b",
        r"\bour methodology (?:for|explains|describes|uses|covers|checks|selects)\b",
        r"\bhuman[- ]reviewed\b",
        r"\bearned (its|their) (place|shelf|spot)\b",
        r"\bno primary source\b", r"\bcould not verify\b", r"\bnot verified,?\s*left out\b",
        r"\bone source from each website\b",
    ],
    "draft or note text": [
        r"\bwork in progress\b", r"\bdraft,\s*not published\b", r"\breference note\b",
        r"\bunder construction\b", r"\bplaceholder (?:text|copy|content|page|section)\b", r"\b(?:todo|tbd)\b",
    ],
    "the page describing itself": [
        r"\bthis (page|site|website|section|dashboard|tool) (is|was|shows|lists|contains|provides|helps|lets|allows)\b",
        r"\b(below|here) (you'll|you will|you can) (find|see)\b", r"\bwelcome to\b", r"\bin this (section|page)\b",
        r"\b(click|tap|select|press) (on )?(the|a|any) \w+ (below|above )?to\b", r"\bscroll down\b",
        r"\bplain[- ](?:english|language) (?:guide|summary|summaries|overview|explanation|tiers?|breakdown|notes?|charts?|tables?|views?|version|copy|text|layout|dashboard)\b",
        r"\bat-a-glance (?:results?|metrics?|numbers?|charts?|tables?|views?|summaries|summary|overview|guide|comparison|dashboard|cards?|stats?|breakdown)\b",
        r"^at a glance(?:\s*[:—–-]|$)",
        r"\b(?:metrics?|numbers?|results?|charts?|tables?|stats?|data|revenue|pricing|plans?|scores?|overview|summary|comparison|performance|progress) at a glance\b",
        r"\beasy[- ]to[- ](?:read|scan|understand) (?:charts?|tables?|graphics?|layouts?|guides?|views?|dashboards?|summaries|summary|tiers?|pages?|sections?|format|overview|copy|text)\b",
        r"\b(?:charts?|tables?|graphics?|layouts?|guides?|views?|dashboards?|summaries|summary|pages?|sections?|copy|text) (?:is |are |that (?:is|are) )?easy[- ]to[- ](?:read|scan|understand)\b",
        r"\bdesigned for (?:clarity|readability|scannability)\b",
    ],
    "filler": [
        r"\b(seamless(ly)?|effortless(ly)?|powerful|robust|cutting[- ]edge|state[- ]of[- ]the[- ]art|world[- ]class|next[- ]gen(eration)?)\b",
        r"\b(simply|just|easily) (click|use|add|run|install|start)\b", r"\bunlock (the|your)\b", r"\btake .{0,20} to the next level\b",
    ],
}
COMPILED = {k: [re.compile(p, re.I) for p in v] for k, v in KINDS.items()}

JUDGE_PROMPT = (
    "You are a first-time visitor to a public web page. Below is its visible text. "
    "List every sentence that tells you something you did not need: text about how the page was made or checked, "
    "draft notes or comment-like text, reassurances you did not ask for, disclaimers that change nothing you would do, "
    "instructions for the obvious, and filler. Quote each sentence, then give a reason in at most eight words. "
    "If the page is fine, say so in one line. Do not suggest additions.\n\nPAGE TEXT:\n"
)


_SKIP_TAGS = frozenset({
    "script", "style", "noscript", "svg", "math", "template", "head", "title",
    "iframe", "noembed", "noframes",
})
_SVG_ALLOW = frozenset({
    "g", "path", "circle", "ellipse", "rect", "line", "polyline", "polygon",
    "defs", "use", "symbol", "clippath", "mask", "lineargradient", "radialgradient",
    "stop", "pattern", "filter", "title", "desc", "metadata", "style",
    "feblend", "fecolormatrix", "fecomponenttransfer", "fecomposite", "feconvolvematrix",
    "fediffuselighting", "fedisplacementmap", "fedistantlight", "fedropshadow", "feflood",
    "fefunca", "fefuncb", "fefuncg", "fefuncr", "fegaussianblur", "feimage", "femerge",
    "femergenode", "femorphology", "feoffset", "fepointlight", "fespecularlighting",
    "fespotlight", "fetile", "feturbulence",
})
_SVG_TEXT_TAGS = frozenset({"title", "desc", "style"})
_HEAD_TAGS = frozenset({
    "base", "basefont", "bgsound", "link", "meta",
    "noframes", "noscript", "script", "style", "template", "title",
})
_RAW_TEXT_TAGS = frozenset({"script", "style", "noscript", "iframe", "noembed", "noframes"})
_BLOCK_TAGS = frozenset({
    "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre",
    "br", "tr", "section", "article", "header", "footer", "nav", "button", "td", "th",
})
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_P_CLOSERS = frozenset({
    "p", "div", "ul", "ol", "nav", "menu", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "dl", "figure", "pre", "section", "article", "header",
    "footer", "main", "aside", "table", "form", "address",
})
_SHELL_TAGS = frozenset({"html", "body", "div", "script"})
_SCRIPT_IN_DATA = re.compile(r"<script(?=[\t\n\r\f />])", re.I | re.ASCII)
_UNFINISHED_TAG_OR_CDATA = re.compile(r"^<(?:[A-Za-z]|!\[CDATA\[)", re.I | re.ASCII)
_LONG_CHARREF = re.compile(r"&#(?:([xX])([0-9a-fA-F]{8,})|([0-9]{8,}))(;?)")


def _clamp_charref(m: re.Match[str]) -> str:
    prefix = m.group(1) or ""
    digits = m.group(2) if prefix else m.group(3)
    semi = m.group(4)
    trimmed = digits.lstrip("0") or "0"
    if (prefix and len(trimmed) > 6) or (not prefix and len(trimmed) > 7):
        return "\ufffd"
    return f"&#{prefix}{trimmed}{semi}"


def _safe_charrefs(source: str) -> str:
    return _LONG_CHARREF.sub(_clamp_charref, source) if "&#" in source else source


class _VisibleTextParser(HTMLParser):
    """Single-pass HTML-to-visible-text extractor using stdlib html.parser.

    Skips raw-text/non-visible HTML blocks; inside <svg> allows only icon-drawing tags
    (_SVG_ALLOW), comments, and tag-free text inside title/desc/style; refuses anything
    else in <svg>, any non-empty <math>, or double-escaped script comments (`<!--` in
    `<script>`) via `refused` -> incomplete/needs_browser.
    """

    CDATA_CONTENT_ELEMENTS = ("script", "style", "noscript", "xmp", "iframe", "noembed", "noframes")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_stack: list[str] = []
        self._skip_counts: dict[str, int] = {}
        self._pre_depth = 0
        self._container_stack: list[list] = []  # [tag, in_menu, has_prose_outside_a, split_indices]
        self._container_counts: dict[str, int] = {}
        self._in_a = False
        self._a_last_ch = ""
        self._after_nav_a = False
        self.parts: list[tuple[bool, str]] = []  # (preserve_newlines, text)
        self.saw_markup = self.saw_script = self.saw_shell = self.refused = False

    def _active_foreign(self) -> str:
        return self.skip_stack[0] if self.skip_stack and self.skip_stack[0] in ("svg", "math") else ""

    def _enter_raw_mode(self, tag: str, escapable: bool = False) -> None:
        if escapable:
            try:
                self.set_cdata_mode(tag, escapable=True)
                return
            except TypeError:
                pass
        self.set_cdata_mode(tag)

    def _push_skip(self, tag: str) -> None:
        if not self.skip_stack:
            self.parts.append((False, " "))
        self.skip_stack.append(tag)
        self._skip_counts[tag] = self._skip_counts.get(tag, 0) + 1

    def _pop_skip_one(self) -> str:
        popped = self.skip_stack.pop()
        left = self._skip_counts[popped] - 1
        if left:
            self._skip_counts[popped] = left
        else:
            del self._skip_counts[popped]
        return popped

    def _close_implicit_head(self) -> None:
        if self.skip_stack == ["head"]:
            self._pop_skip_one()

    def _in_nav_menu(self) -> bool:
        return bool(self._container_stack and self._container_stack[-1][1])

    def _note_prose(self) -> None:
        if self._container_stack and not self._in_a:
            self._container_stack[-1][2] = True

    def _pop_container_one(self) -> str:
        tag, in_menu, has_prose, splits = self._container_stack.pop()
        left = self._container_counts[tag] - 1
        if left:
            self._container_counts[tag] = left
        else:
            del self._container_counts[tag]
        if in_menu and not has_prose:
            for idx in splits:
                self.parts[idx] = (True, " \n ")
        if has_prose and self._container_stack and tag not in _BLOCK_TAGS:
            self._container_stack[-1][2] = True
        return tag

    def flush_containers(self) -> None:
        while self._container_stack:
            self._pop_container_one()

    def _push_container(self, tag: str) -> None:
        if self._container_stack and self._container_stack[-1][0] == "p" and tag in _P_CLOSERS:
            self._pop_container_one()
        elif self._container_stack and self._container_stack[-1][0] == "li" and tag == "li":
            self._pop_container_one()
        if tag == "nav":
            in_menu = not self._container_counts.get("blockquote")
        elif tag in ("ul", "ol", "li", "menu"):
            in_menu = self._in_nav_menu()
        elif tag == "div":
            in_menu = bool(self._container_stack and self._container_stack[-1][0] == "nav" and self._container_stack[-1][1])
        else:
            in_menu = False
        self._container_stack.append([tag, in_menu, False, []])
        self._container_counts[tag] = self._container_counts.get(tag, 0) + 1
        self._after_nav_a = False

    def _close_container(self, tag: str) -> None:
        if self._container_counts.get(tag):
            while self._container_stack:
                if self._pop_container_one() == tag:
                    break
            if tag in _BLOCK_TAGS:
                self._in_a = False
                self._a_last_ch = ""
                self._after_nav_a = False

    def _emit_tag(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append((True, " \n "))
            self._after_nav_a = False
        else:
            self.parts.append((False, " "))

    def _note_tags(self, tag: str) -> None:
        if tag == "script":
            self.saw_script = True
        if tag in _SHELL_TAGS and (not self.skip_stack or self.skip_stack == ["head"]):
            self.saw_shell = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.saw_markup = True
        if tag not in _HEAD_TAGS:
            self._close_implicit_head()
        self._note_tags(tag)
        foreign = self._active_foreign()
        if foreign:
            if foreign == "math" or tag not in _SVG_ALLOW or self.skip_stack[-1] in _SVG_TEXT_TAGS:
                self.refused = True
            elif tag in _SVG_TEXT_TAGS:
                self._push_skip(tag)
            return
        if tag == "template" and any(k == "shadowrootmode" for k, _ in attrs):
            self.refused = True
        if tag in _SKIP_TAGS:
            self._push_skip(tag)
            return
        if not self.skip_stack:
            if tag == "plaintext":
                self.refused = True
            if tag == "pre":
                self._pre_depth += 1
            if tag != "a" and tag not in _VOID_TAGS:
                self._push_container(tag)
            if tag == "a":
                if self._in_nav_menu() and self._after_nav_a:
                    self._container_stack[-1][3].append(len(self.parts))
                    self.parts.append((False, " "))
                    self._after_nav_a = False
                else:
                    self._emit_tag(tag)
                self._in_a = True
                self._a_last_ch = ""
            else:
                self._emit_tag(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        foreign = self._active_foreign()
        if foreign:
            self.saw_markup = True
            self._note_tags(tag)
            if foreign == "math" or tag not in _SVG_ALLOW or self.skip_stack[-1] in _SVG_TEXT_TAGS:
                self.refused = True
            return
        if tag in _SKIP_TAGS and tag not in ("svg", "math"):
            self.handle_starttag(tag, attrs)
            if tag in _RAW_TEXT_TAGS or tag == "title":
                self._enter_raw_mode(tag, escapable=(tag == "title"))
            return
        if tag in ("textarea", "xmp"):
            self.handle_starttag(tag, attrs)
            self._enter_raw_mode(tag, escapable=(tag == "textarea"))
            return
        self.saw_markup = True
        if tag not in _HEAD_TAGS:
            self._close_implicit_head()
        self._note_tags(tag)
        if not self.skip_stack:
            if tag == "plaintext":
                self.refused = True
            self.parts.append((False, " ")) if tag in _SKIP_TAGS else self._emit_tag(tag)

    def handle_endtag(self, tag: str) -> None:
        self.saw_markup = True
        if self.skip_stack:
            foreign = self._active_foreign()
            if foreign == "math" and tag != "math":
                self.refused = True
            elif foreign == "svg" and tag != "svg" and (
                tag not in _SVG_ALLOW or (tag in _SVG_TEXT_TAGS and self.skip_stack[-1] != tag)
            ):
                self.refused = True
            if self._skip_counts.get(tag):
                while self.skip_stack:
                    if self._pop_skip_one() == tag:
                        break
                if not self.skip_stack:
                    self.parts.append((False, " "))
            return
        if tag == "pre" and self._pre_depth > 0:
            self._pre_depth -= 1
        if tag != "a" and tag not in _VOID_TAGS:
            self._close_container(tag)
        self._emit_tag(tag)
        if tag == "a":
            if self._a_last_ch in ".!?" and self._container_stack:
                self._container_stack[-1][2] = True
            self._in_a = False
            self._a_last_ch = ""
            if self._in_nav_menu():
                self._after_nav_a = True

    def handle_data(self, data: str) -> None:
        if self.skip_stack == ["head"] and data.strip():
            self._close_implicit_head()
        if self.skip_stack:
            foreign = self._active_foreign()
            if foreign == "math" and data.strip():
                self.refused = True
            elif foreign == "svg":
                if self.skip_stack[-1] not in _SVG_TEXT_TAGS and data.strip():
                    self.refused = True
                elif self.skip_stack[-1] in ("style", "title") and "<" in data:
                    self.refused = True
            elif (self.cdata_elem == "script" or self.skip_stack[-1] == "script") and "<!--" in data:
                self.saw_script = True
                self.refused = True
            if (foreign or self.cdata_elem != "title") and _SCRIPT_IN_DATA.search(data):
                self.saw_script = True
            return
        stripped = data.strip()
        if stripped:
            self._after_nav_a = False
            if self._in_a:
                self._a_last_ch = stripped[-1]
            else:
                self._note_prose()
        self.parts.append((self._pre_depth > 0, data))

    def handle_comment(self, data: str) -> None:
        self.saw_markup = True
        if self._active_foreign() == "math":
            self.refused = True
        elif not self.skip_stack:
            self.parts.append((False, " "))

    def handle_decl(self, decl: str) -> None:
        self.saw_markup = True

    def parse_html_declaration(self, i: int) -> int:
        if self._active_foreign() and self.rawdata.startswith("<![", i):
            self.refused = True
        if not self._active_foreign() and self.rawdata[i:i + 9].upper() == "<![CDATA[":
            gt = self.rawdata.find(">", i + 2)
            if gt < 0:
                return -1
            self.handle_comment(self.rawdata[i + 2:gt])
            return gt + 1
        return super().parse_html_declaration(i)

    def parse_comment(self, i: int, report: int = 1) -> int:
        if self.rawdata.startswith(">", i + 4):
            if report:
                self.handle_comment("")
            return i + 5
        if self.rawdata.startswith("->", i + 4):
            if report:
                self.handle_comment("")
            return i + 6
        return super().parse_comment(i, report)


def _extract(source: str) -> tuple[str, bool, bool, bool]:
    safe = _safe_charrefs(source)
    parser = _VisibleTextParser()
    parse_failed = False
    tail = ""
    had_markup_before_close = False
    try:
        parser.feed(safe)
        tail = parser.rawdata
        had_markup_before_close = parser.saw_markup
        parser.close()
    except ValueError:
        parse_failed = True
    unfinished_markup = len(tail) > 1 and tail != "</" and tail.startswith("<") and not tail.startswith("<!--")
    if not parse_failed and (not parser.saw_markup or (not had_markup_before_close and unfinished_markup)):
        try:
            plain = html.unescape(safe)
        except ValueError:
            plain = safe
            parse_failed = True
        return re.sub(r"[ \t\r\f\v]+", " ", plain), False, False, parse_failed
    incomplete = parse_failed or parser.refused or bool(parser.skip_stack) or (parser.cdata_elem is not None)
    if unfinished_markup:
        if _UNFINISHED_TAG_OR_CDATA.match(tail):
            incomplete = True
        if not parser.skip_stack and parser.cdata_elem is None and tail[:9].upper() != "<![CDATA[":
            try:
                parser.parts.append((False, html.unescape(tail)))
            except ValueError:
                parser.parts.append((False, tail))
                incomplete = True
            if tail.strip():
                parser._note_prose()
    parser.flush_containers()
    text = "".join(s if keep_nl else re.sub(r"[\r\n]+", " ", s) for keep_nl, s in parser.parts)
    return re.sub(r"[ \t\r\f\v]+", " ", text), parser.saw_script, parser.saw_shell, incomplete


def visible_text(source: str) -> str:
    """Return the visitor-visible text of an HTML page or plain-text document."""
    return _extract(source)[0]


def sentences(text: str) -> list[str]:
    parts = []
    for block in text.split("\n"):
        parts += re.split(r"(?<=[.!?])\s+(?=[A-Za-z0-9\"'])", block.strip())
    return [p.strip() for p in parts if p.strip()]


def _local_file(target: str, root: Path) -> Path:
    if not target or "\x00" in target:
        raise Fail(f"invalid local file target: {target!r}")
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", target):
        raise Fail(f"--local-only refuses URLs: {target}")
    p = Path(target)
    if p.is_absolute():
        raise Fail(f"--local-only requires a repo-relative file: {target}")
    base = root.resolve()
    cur = base
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise Fail(f"--local-only refuses path escaping directory: {target}")
        cur = cur / part
        if cur.is_symlink():
            raise Fail(f"--local-only refuses symlinks: {target}")
    try:
        resolved = cur.resolve()
        resolved.relative_to(base)
    except (OSError, ValueError) as e:
        raise Fail(f"--local-only invalid file ({target}): {e}") from None
    if not resolved.is_file():
        raise Fail(f"no such file: {target}")
    return resolved


def read(target: str, local_only: bool = False, root: str | Path = ".") -> str:
    if local_only:
        p = _local_file(target, Path(root))
        try:
            return p.read_text(errors="replace")
        except OSError as e:
            raise Fail(f"could not read {target}: {e}") from None
    if re.match(r"https?://", target):
        try:
            req = urllib.request.Request(target, headers={"User-Agent": "overbuilt-words-check"})
            with urllib.request.urlopen(req, timeout=20) as r:
                body, charset = r.read(), r.headers.get_content_charset() or "utf-8"
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise Fail(f"could not fetch {target}: {e}") from None
        try:
            return body.decode(charset, "replace")
        except LookupError:  # a charset name Python does not know
            return body.decode("utf-8", "replace")
    p = Path(target)
    if not p.is_file():
        raise Fail(f"no such file: {target}")
    try:
        return p.read_text(errors="replace")
    except OSError as e:
        raise Fail(f"could not read {target}: {e}") from None


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def check(source: str, never_flag: list[str] | None = None, min_words: int = 20) -> dict:
    text, saw_script, saw_shell, incomplete = _extract(source)
    sents = sentences(text)
    keep = [_norm(p) for p in (never_flag or []) if isinstance(p, str) and sum(ch.isalnum() for ch in p) >= 3]
    found = []
    judge_sents = []
    skipped = 0
    for s in sents:
        norm_s = _norm(s)
        if keep and any(p in norm_s for p in keep):
            skipped += 1
            continue
        judge_sents.append(s)
        for k, rxs in COMPILED.items():
            if any(rx.search(s) for rx in rxs):
                found.append({"kind": k, "sentence": s})
                break
    total = sum(len(s.split()) for s in sents)
    flagged = sum(len(f["sentence"].split()) for f in found)
    needs_browser = incomplete
    if not needs_browser and not found and total < min_words:
        needs_browser = saw_script or (total == 0 and saw_shell)
    return {"words": total, "sentences": len(sents), "flagged": found, "flagged_words": flagged,
            "skipped": skipped, "share": flagged / total if total else 0.0,
            "needs_browser": needs_browser, "incomplete": incomplete, "min_words": min_words,
            "text": "\n".join(judge_sents) if skipped else text}


def judge(text: str, command: str) -> str:
    """Pipe the page text and the visitor prompt to any command that reads stdin."""
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise Fail(f"the judge command could not be read: {e}") from None
    if not argv:
        raise Fail("the judge command is empty")
    try:
        r = subprocess.run(argv, input=JUDGE_PROMPT + text[:20000], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Fail(f"the judge command failed: {e}") from None
    if r.returncode != 0:
        raise Fail(f"the judge command exited {r.returncode}: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def render(target: str, r: dict, judged: str | None = None) -> str:
    if r.get("needs_browser"):
        if r.get("incomplete"):
            out = [
                f"words: {safe_text(target)}: {r['words']} visible words; cannot check completely (unclosed markup or parser limit, needs a browser)",
                "  not checked: markup ended unclosed or hit a parser limit; render it in a browser for a complete check",
            ]
            for f in r["flagged"]:
                shown = f["sentence"] if len(f["sentence"]) <= 220 else f["sentence"][:217] + "..."
                out.append(f"  ! {f['kind']}: {safe_text(shown)}")
            return "\n".join(out)
        out = [
            f"words: {safe_text(target)}: {r['words']} visible words; cannot check (script-drawn page, needs a browser)",
            f"  not checked: fewer than {r.get('min_words', 20)} visible words in the raw HTML; render it in a browser first",
        ]
        return "\n".join(out)
    skipped = f"; {r['skipped']} skipped by never-flag" if r.get("skipped") else ""
    out = [f"words: {safe_text(target)}: {r['words']} visible words; {len(r['flagged'])} sentences a visitor did not need "
           f"({r['share']:.0%} of the words){skipped}"]
    for f in r["flagged"]:
        shown = f["sentence"] if len(f["sentence"]) <= 220 else f["sentence"][:217] + "..."
        out.append(f"  ! {f['kind']}: {safe_text(shown)}")
    if not r["flagged"]:
        out.append("  nothing flagged by the rules")
    if judged is not None:
        out += ["  a model's read as a visitor:"] + [f"    | {safe_text(ln)}" for ln in judged.splitlines()]
    return "\n".join(out)
