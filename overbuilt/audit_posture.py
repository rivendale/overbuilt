"""Deterministic repository hygiene posture summary for `overbuilt audit`."""
from __future__ import annotations

import json
import re
from collections.abc import Callable

from .common import Fail, git_bytes

_SHA40 = re.compile(r"^[0-9a-fA-F]{40}$")
_SHA256_DIGEST = re.compile(r"@sha256:[0-9a-fA-F]{64}$")
_WF_USES = re.compile(r"""^[ \t]*(?:-[ \t]+)?(?:"uses"|'uses'|uses)[ \t]*:[ \t]*["']?([^"'\s#]+)["']?[ \t]*$""")
_DOCKER_FROM = re.compile(
    r"^[ \t]*FROM[ \t]+(?:--platform=\S+[ \t]+)?([^\s#]+)(?:[ \t]+AS[ \t]+([A-Za-z0-9_.-]+))?",
    re.I,
)
_WHOLE_VAR = re.compile(r"\$(?:\w+|\{[^}]+\})")
_COMMENT = re.compile(r"(?:^|[ \t])#.*$")
_TOP_KEY = re.compile(r"""^(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_JOB_KEY = re.compile(r"""^([ \t]+)(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_PROP_KEY = re.compile(r"""^[ \t]+(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))[ \t]*:(.*)$""")
_CANCEL_FALSE_LINE = re.compile(
    r"""^[ \t]+['\"]?cancel-in-progress['\"]?[ \t]*:[ \t]*['\"]?false['\"]?[ \t]*$""", re.I
)
_CANCEL_FALSE_INLINE = re.compile(
    r"""['\"]?cancel-in-progress['\"]?[ \t]*:[ \t]*['\"]?false['\"]?(?=[ \t,}]|$)""", re.I
)
_PAGES_ACTIONS = ("actions/deploy-pages@", "actions/upload-pages-artifact@")
_EXAMPLE_SEGMENTS = frozenset({"example", "examples", "dev", "demo", "demos", "test", "tests", "fixtures", "__fixtures__", "testdata"})


def _is_example_path(path: str) -> bool:
    parts = path.lower().split("/")
    if any(seg in _EXAMPLE_SEGMENTS for seg in parts[:-1]):
        return True
    base = parts[-1]
    return any(tok in base for tok in (".dev", ".example", ".test", "-dev", "-example"))


def _strip_comment(line: str) -> str:
    return _COMMENT.sub("", line, count=1)


def _key_name(m: re.Match[str], start: int = 1) -> str:
    return m.group(start) or m.group(start + 1) or m.group(start + 2)


def compute_posture(
    root,
    *,
    read_head: Callable,
    is_allowed: Callable[[str], bool],
    is_workflow: Callable[[str], bool],
    is_dockerfile: Callable[[str], bool],
    is_mcp_config: Callable[[str], bool],
    is_fixture_path: Callable[[str], bool],
    audit_mcp_file: Callable,
) -> dict:
    """Compute a deterministic, offline hygiene posture summary from HEAD."""
    try:
        raw = git_bytes(["ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD"], root)
    except Fail:
        tracked: list[str] = []
    else:
        tracked = [p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]

    actions_pinned = actions_total = 0
    docker_pinned = docker_total = docker_example_unpinned = 0
    mcp_configs = mcp_pinned = mcp_total = 0
    jobs_with_timeout = jobs_total = 0
    pages_workflows = pages_cancel_false = 0

    for path in tracked:
        if is_allowed(path):
            continue

        if is_workflow(path):
            text = read_head(root, path)
            if not text:
                continue
            lines = text.splitlines()
            is_pages = False
            top_keys: dict[str, tuple[int, str]] = {}
            for idx, ln in enumerate(lines, 1):
                clean = _strip_comment(ln)
                if not clean.strip():
                    continue
                if ln[0] not in (" ", "\t"):
                    km = _TOP_KEY.match(clean)
                    if km:
                        top_keys[_key_name(km)] = (idx, km.group(4))
                um = _WF_USES.match(clean)
                if um:
                    ref = um.group(1)
                    if ref.startswith(_PAGES_ACTIONS):
                        is_pages = True
                    if "@" in ref and not ref.startswith(("./", "docker://")):
                        target, pin = ref.rsplit("@", 1)
                        if "/" in target:
                            actions_total += 1
                            if _SHA40.fullmatch(pin):
                                actions_pinned += 1

            if "jobs" in top_keys:
                jobs_line = top_keys["jobs"][0]
                jobs_indent: int | None = None
                cur_body: list[str] | None = None
                job_bodies: list[list[str]] = []
                for ln in lines[jobs_line:]:
                    clean = _strip_comment(ln)
                    if not clean.strip():
                        continue
                    indent = len(clean) - len(clean.lstrip(" \t"))
                    if indent == 0:
                        break
                    if jobs_indent is None:
                        jobs_indent = indent
                    if indent == jobs_indent and _JOB_KEY.match(clean):
                        if cur_body is not None:
                            job_bodies.append(cur_body)
                        cur_body = []
                        continue
                    if cur_body is not None:
                        cur_body.append(clean)
                if cur_body is not None:
                    job_bodies.append(cur_body)

                for body in job_bodies:
                    indents = [len(b) - len(b.lstrip(" \t")) for b in body if b.strip()]
                    if not indents:
                        continue
                    prop_ind = min(indents)
                    keys: set[str] = set()
                    for b in body:
                        if len(b) - len(b.lstrip(" \t")) == prop_ind:
                            pm = _PROP_KEY.match(b)
                            if pm:
                                keys.add(_key_name(pm))
                    if "runs-on" in keys:
                        jobs_total += 1
                        if "timeout-minutes" in keys:
                            jobs_with_timeout += 1

            if is_pages:
                pages_workflows += 1
                if "concurrency" in top_keys:
                    c_line, c_rest = top_keys["concurrency"]
                    if c_rest.strip():
                        if _CANCEL_FALSE_INLINE.search(c_rest):
                            pages_cancel_false += 1
                    else:
                        for ln in lines[c_line:]:
                            clean = _strip_comment(ln)
                            if not clean.strip():
                                continue
                            if ln[0] not in (" ", "\t"):
                                break
                            if _CANCEL_FALSE_LINE.match(clean):
                                pages_cancel_false += 1
                                break

        if is_dockerfile(path) and not is_fixture_path(path):
            text = read_head(root, path)
            if not text:
                continue
            example = _is_example_path(path)
            stages: set[str] = set()
            for ln in text.splitlines():
                m = _DOCKER_FROM.match(ln)
                if not m:
                    continue
                image, alias = m.group(1), m.group(2)
                if (
                    image.lower() != "scratch"
                    and not _WHOLE_VAR.fullmatch(image)
                    and image.lower() not in stages
                ):
                    pinned = bool(_SHA256_DIGEST.search(image))
                    if example:
                        if not pinned:
                            docker_example_unpinned += 1
                    else:
                        docker_total += 1
                        if pinned:
                            docker_pinned += 1
                if alias:
                    stages.add(alias.lower())

        if is_mcp_config(path) and not is_fixture_path(path):
            text = read_head(root, path)
            if not text:
                continue
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue
            mcp_configs += 1
            bad_servers: set[tuple[str, str]] = set()
            audit_mcp_file(root, path, path, _bad_servers=bad_servers)
            srv_ids: set[tuple[str, str]] = set()
            for key in ("mcpServers", "servers"):
                srvs = data.get(key)
                if isinstance(srvs, dict):
                    for sname, cfg in srvs.items():
                        if isinstance(sname, str) and isinstance(cfg, dict):
                            srv_ids.add((key, sname))
            mcp_total += len(srv_ids)
            mcp_pinned += len(srv_ids - bad_servers)

    return {
        "actions": {"pinned": actions_pinned, "total": actions_total},
        "dockerfiles": {
            "pinned": docker_pinned,
            "total": docker_total,
            "example_unpinned": docker_example_unpinned,
        },
        "mcp": {"configs": mcp_configs, "pinned": mcp_pinned, "total": mcp_total},
        "workflows": {
            "jobs_with_timeout": jobs_with_timeout,
            "jobs_total": jobs_total,
            "pages_workflows": pages_workflows,
            "pages_cancel_false": pages_cancel_false,
        },
    }


def render_posture(posture: dict) -> str:
    """Render a compact deterministic one-line posture summary."""
    parts: list[str] = []
    act = posture.get("actions", {})
    if act.get("total", 0):
        parts.append(f"actions {act['pinned']}/{act['total']} SHA-pinned")
    dk = posture.get("dockerfiles", {})
    if dk.get("total", 0) or dk.get("example_unpinned", 0):
        ex = f" ({dk['example_unpinned']} example unpinned)" if dk.get("example_unpinned", 0) else ""
        parts.append(f"docker {dk['pinned']}/{dk['total']} digest-pinned{ex}")
    mcp = posture.get("mcp", {})
    if mcp.get("configs", 0):
        parts.append(f"mcp {mcp['pinned']}/{mcp['total']} pinned")
    wf = posture.get("workflows", {})
    if wf.get("jobs_total", 0):
        parts.append(f"timeout {wf['jobs_with_timeout']}/{wf['jobs_total']} jobs")
    if wf.get("pages_workflows", 0):
        parts.append(f"pages cancel-false {wf['pages_cancel_false']}/{wf['pages_workflows']}")
    return "posture: " + (", ".join(parts) if parts else "no workflow/container/MCP files")
