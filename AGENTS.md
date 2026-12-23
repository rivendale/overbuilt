# AGENTS.md: overbuilt

Zero-dependency Python 3.11+ CLI and GitHub composite action (`ai-check-overbuilt`) measuring what coding agents overbuild.

## Modules

- `overbuilt/`: `tests_check.py`, `orphans_check.py`, `break_check.py`, `old_check.py`, `process_check.py`, `words_check.py`, `rules_check.py`, `audit_check.py`, `audit_hooks.py`, `audit_vite.py`, `ship_check.py`, `init_cmd.py`, `cli.py`, `common.py`.
- `action.yml`: composite GitHub Action running `check` (`tests`, `rules`, `audit`) and optional `words --local-only`.
- `tests/`: focused stdlib `unittest` modules (`test_*.py` + `_helpers.py`) with hostile fixtures.

## Rules

- **Zero runtime dependencies:** Python 3.11+ standard library only.
- **Report-only by default:** exit `0` unless `--strict` (`1`) or unable to run (`2`). Never auto-decide or auto-edit.
- **Pin everything and never echo secrets:** escape untrusted text via `safe_text`; redact matched tokens in `audit` / `ship`.
- **Dogfood:** changes must pass `python3 -m overbuilt rules --strict` and `audit --base origin/main --strict`.
- **Public repo reviews:** run read-only second-vendor review + `claude-reviewer` for architectural/security diffs before merge via `Author:` / `Tier:` PR gate.

## Verify

```bash
python3 -m unittest discover -s tests -v
python3 -m overbuilt check --base origin/main --strict
```
