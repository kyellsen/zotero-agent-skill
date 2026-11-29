---
description: Audit test code for quality, correct markers, and anti-patterns
---

1. Ensure the user has provided a target scope (e.g., `/test-audit sensors` or `/test-audit all`). If not, ask them which module they want to audit.
2. Read the testing conventions. The tier rules are stated in step 6 below and
   registered as markers in `pyproject.toml`; the project's own files say more:
   - `pyproject.toml` section `[tool.pytest.ini_options]` — the registered markers
   - `docs/development/testing.md` — anti-patterns, naming, the data tests may read
   - `AGENTS.md`, if it has a testing rule of its own — it may narrow the tiers
3. Locate all test files for the given target scope under `tests/unit/`, `tests/integration/`, `tests/system/` — in a monorepo, the same three under each `packages/<name>/tests/`.
4. Read the Python test files in the discovered directories.
5. **No Code Changes!** Your task is strictly an audit. Do not use file editing tools.
6. Evaluate the test code against these rules:
   - **Markers:** Every test function MUST have exactly one `@pytest.mark.unit`, `.integration`, or `.system` marker.
   - **Directory Match:** Tests in `tests/unit/` (or `packages/<name>/tests/unit/`) must use `@pytest.mark.unit`, etc.
   - **Anti-Patterns (testing.md §3.1):** Flag Existence/Import Tests, Trivial Equality, Call-Chain Mirroring, Mock-Heavy Verification.
   - **Delete vs. Refactor (testing.md §3.2):** Recommend DELETE for valueless tests, REFACTOR for brittle but valuable ones.
   - **Layer Rules** (the three tiers; the project's own `AGENTS.md` may say more):
     - Unit: no network, local I/O under 1 MB, under a second per test
     - Integration: real files or checked-in data, self-contained, never the network
     - System: the full pipeline end to end; a test that needs a data root, the network or a running service belongs here
   - **Gatekeeper Tests:** Where the project reads a foreign binary or vendor format, verify a test exists that compares the parser's output against the vendor's own export. Skip this point if the project has no such format.
7. Present your findings in your chat response. **CRITICAL:** Do NOT write report files to the repository.
8. Ask the user if they'd like you to start fixing based on the audit results.
