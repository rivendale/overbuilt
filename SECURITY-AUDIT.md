# Defensive & Adversarial Audit Guide

Distilled, model-invariant security and review practices for repositories built with AI coding agents, LLM workflows, MCP servers, and autonomous tools.

## 1. Three modes of adversarial review

**A review is evidence to examine, not an approval.** Always run the review in a separate session (and for high-risk changes, a second model vendor) that did not write the work.

- **`redteam` (plans, claims, decisions):** Challenge assumptions, failure modes, and unverified numbers before writing code.
- **`pr-review` (frozen diffs):** Audit one exact commit SHA for real bugs, security/privacy regressions, and tests that cannot fail.
- **`assess` (incoming tools, repos, prompts):** Check license, maintenance, permissions, and blast radius before bringing any dependency or skill into a workspace.

Minimal paste-in review prompt for a fresh session:

```text
Original request: [paste the request verbatim]
Work: [paste the diff, plan, claim, or tool]
Context: [stakes, hard boundaries, and evidence you may inspect]

List only concrete findings. For each finding, name the exact location, what fails or can be abused, and how to verify it. Do not invent style nits or suggest unrequested features.
```

## 2. Five defensive surfaces to audit

In incidents observed by the UK NCSC, agentic offensive frameworks did not rely on novel weaknesses—they exploited **familiar, known weaknesses** exhaustively in minutes at low cost (UK NCSC, [*Familiar weaknesses, exploited faster: defending against agentic cyber attacks*](https://www.ncsc.gov.uk/blogs/familiar-weaknesses-exploited-faster-defending-against-agentic-cyber-attacks), Nov 2026). Closing routine exposure mechanically across every surface matters more than chasing exotic threats:

1. **Untrusted code & prompt injection:** Inspect unfamiliar repositories, PRs from external forks, and downloaded model/prompt files in a **read-only** sandbox first. Never auto-install rules, scripts, or shell commands from screenshots, chat templates, or external web pages.
2. **Data boundaries & zero-egress privacy:** If data may never reach a third party (regulated client records, secrets, private family data), the model, search index, and PII scrubber must run locally with telemetry off and verifiable zero external egress. Never pass secrets in CLI arguments or commit `.env`, keys, or credentials.
3. **MCP servers & tool schemas (6-stage hygiene):** Broad, entity-shaped MCP tool responses leak PII into model context and logs.
   - Classify fields → scope tool schemas to minimal needed fields → cap response sizes → enforce boundary middleware → sanitize logs → add **canary-PII CI tests** that fail if synthetic marker records leak through any tool output.
   - Reference: InfoQ, [*Privacy-Aware MCP Servers Runbook*](https://www.infoq.com/articles/privacy-aware-mcp-servers-runbook).
4. **Capability-scoped agent sandboxes:** Give autonomous agents an explicit **allow-list** of capabilities and a hard **deny-list** (no production deploys, wallets/keys, secrets, arbitrary network/code exec) with runtime schema validation on every command and deterministic, replayable transcripts.
5. **Supply chain & license pinning:** Pin GitHub Actions, MCP server declarations (`uvx`/`npx`/`git+` in `.mcp.json` / `mcp_config.json`), install scripts, and borrowed tools to reviewed full commit SHAs or exact versions (never mutable `@main`, `@latest`, or floating ranges in security-sensitive configs). Verify licenses (MIT / Apache-2.0 / BSD vs. GPL / commercial restrictions) before reusing code or model weights. Keep `overbuilt audit` offline; enforce a complementary **14-day minimum publish-age cooldown** for newly added npm/Cargo/PyPI versions in local pre-push gates (failing closed unless an explicit `<ecosystem>:<name>@<version>` exception names a `CVE-` or `GHSA-` advisory).
6. **Four-layer cloud credential-debt audits & telemetry blindness:** Finding zero static service-account JSON keys is insufficient—audit (a) static keys, (b) orphaned/retired SAs retaining DB roles or external Workload Identity Federation trust, (c) legacy default platform SAs still holding broad roles like `Editor`, and (d) API-restricted keys lacking IP/app restrictions. When Data Access logs or policy recommenders are off, 90-day audit queries return `[]` even for active impersonated SAs; cross-check live workload attachments, per-SA IAM policies, audit logs, and IaC before calling an identity dormant.
7. **Beyond prompt injection (auth, tenant isolation, CBOM):** Pair prompt fuzzing with synthetic-account tests for broken business logic, missing per-action authorization on agent/MCP/gateway routes, and cross-tenant isolation boundaries. Maintain a lightweight Cryptographic Bill of Materials (active key/cert inventory plus read-only TLS 1.3 hybrid key-exchange checks on public edges), and benchmark multi-model code scanners against single-model baselines on a fixed diff sample before expanding spend.

## 3. Planted-defect evaluation

Never trust a security or hygiene check that only ever prints `0 findings`:
- Pair every check with at least one **planted-defect fixture** (a canary secret, a path-traversal symlink, an injected prompt string, or a broken invariant) and assert that the check catches it.
- Keep the evaluator outside the generator: the agent that wrote the change does not decide whether its own safety gate passed.

## 4. Deterministic cages for stochastic models (12-stage AI security map)

Regex filters and system-prompt rules are probabilistic; attackers bypass them with multi-turn framing or indirect payloads. Durable AI security puts deterministic infrastructure around every stochastic model:

| Stage | Domain | Deterministic cage / infrastructure control |
| --- | --- | --- |
| 1 | LLM threat vectors & prompt injection | Treat all user, web, email, and repo text as untrusted data; separate control plane from data plane and test multi-turn attacks (e.g., Crescendo). |
| 2 | Agentic security & MCP tool poisoning | Intercepting tool-call proxy with strict JSON-RPC schema validation, allow-listed verbs, descriptor hash pinning (rug-pull defense), and zero-trust blast-radius caps. |
| 3 | Data privacy, PII & cryptography | Pre/post-flight tokenization middleware (swap SSNs/cards for deterministic UUIDs before inference, restore after) with append-only audit logs; TEEs for regulated workloads. |
| 4 | RAG security & data exfiltration | Enforce document-level RBAC in the retriever query *before* ranking or context assembly—never in the prompt. |
| 5 | Automated red teaming & fuzzing | Continuous CI fuzz gates (e.g., [NVIDIA garak](https://github.com/NVIDIA/garak), [Microsoft PyRIT](https://github.com/Azure/PyRIT)) failing PRs if jailbreak rate exceeds threshold. |
| 6 | Non-human identity & agent auth | **Beyond Zero** transaction-level trust (Heather Adkins, Google Cloud 2027 Security Forecast, Nov 2026): first-class least-privileged agent identities and point-in-time per-transaction authorization (ephemeral OAuth2 machine flows, SPIFFE/SPIRE, short-lived JWTs) — no shared human service accounts or master keys. |
| 7 | AI supply chain & model integrity | AI-SBOM, cryptographic hash/signature verification on weights, safe formats (safetensors over pickle), SHA-pinned CI actions, and pinned MCP server sources (`overbuilt audit` flags unpinned `git+`/`npx`/`uvx` entries). |
| 8 | Guardrails & output validation | Network-layer output proxy combining grammar-constrained decoding (CFG) and secondary lightweight classifiers before responses reach users. |
| 9 | Multi-agent swarm security | Inter-agent A2A sanitization proxy stripping instructions and PII from state passed between Researcher and Coder agents. |
| 10 | Observability, auditing & forensics | **Decision Integrity** tamper-proof traces (Karthik Narain, Google Cloud 2027 Security Forecast, Nov 2026): record inputs, reasoning, tools called, redacted parameters, and policy verdict (`O_NOFOLLOW`, `0o600` append-only JSONL / OpenTelemetry security spans), plus tool-anomaly alerts and automated credential revocation. |
| 11 | Compliance & governance | Compliance-as-code generating risk-tier assessments (EU AI Act, NIST AI RMF, ISO 42001) and model cards on every deploy. |
| 12 | Public CVEs & security portfolios | Responsible disclosure, reproducible exploit-chain fixtures, and technical teardowns of real open-source AI framework flaws. |
