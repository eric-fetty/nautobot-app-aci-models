# Review: eric-fetty/nautobot-app-aci-models

**Date:** 2026-12-24 · **Reviewer:** Pip (local agent), findings verified on devbox
**Repo:** https://github.com/eric-fetty/nautobot-app-aci-models @ `main` (54986b3)
**Scope:** Full static + dynamic review of an AI-first-attempt Nautobot app (~33k lines Python, 22 tests). Un-tested by Eric before review.

---

## 1. Environment & how findings were verified

All results below were produced on **devbox** (`root@devbox.tail961e8e.ts.net`, Tailscale SSH, Ubuntu 24.04, Python 3.12.3) using the repo's own poetry+invoke Docker flow — not a hand-rolled venv:

```bash
# from pip
rsync -a --exclude .venv --exclude __pycache__ --exclude development/creds.env \
  ~/Work/nautobot-app-aci-models/ root@devbox.tail961e8e.ts.net:/opt/aci-models/src/

# on devbox
cd /opt/aci-models/src
export INVOKE_NAUTOBOT_ACI_MODELS_EPHEMERAL_PORTS=true
/root/.local/bin/invoke build                              # image: nautobot-aci-models/nautobot:3.1.0-py3.12
/root/.local/bin/invoke unittest --skip-docs-build --no-input
/root/.local/bin/invoke ruff / yamllint / djlint / markdownlint
/root/.local/bin/invoke pylint
/root/.local/bin/invoke check-migrations
docker run --rm --entrypoint mkdocs nautobot-aci-models/nautobot:3.1.0-py3.12 \
  build --no-directory-urls --strict
```

Secondary check on pip: app installed into a Python 3.13 venv against **Nautobot 3.3.2** — `nautobot-server migrate` completed cleanly (jobs registered, no model/migration drift). This supports the "works on newer Nautobot" claim beyond the 3.1.0 floor.

## 2. Results summary

| Check | Result |
| --- | --- |
| Docker build (NB 3.1.0 / py3.12) | PASS |
| `migrate` + `post_upgrade` | PASS — 7 app jobs register |
| Unit tests (`invoke unittest`) | **22/22 OK**, 53.8s |
| Same suite under coverage | 22/22 OK, 63.7s |
| ruff (0.5.5) | PASS — all checks |
| pylint + pylint-django/nautobot | **10.00/10**, 60 modules |
| djlint | 7 files, 0 errors |
| markdownlint | clean |
| yamllint | 1 warning (see F5) |
| `invoke check-migrations` | "No changes detected" — no drift |
| mkdocs `--strict` build | PASS, 4.1s |
| Migrate on Nautobot 3.3.2 / py3.13 (pip) | PASS |

Code quality observations (positive): strict canonical-JSON codec with digest-gated identity (`intent/canonical.py`, `models/base.py`), thoughtful `MetadataStamper` batching, clean permission helpers with ObjectPermission-aware querysets, allowlisted vendor renderers, no stubs/TODOs left in shipped code, docstrings everywhere. The architecture docs (`docs/dev/aci-*.md`) match the implementation.

---

## 3. Findings to mitigate

### F1 — Phantom `ltm-2.4` branch referenced by upstream monitor (HIGH — will fail CI)

`.github/workflows/upstream_testing.yml` matrix includes:

```yaml
- nautobot_branch: "ltm-2.4"
  app_branch: "ltm-2.4"
```

but `git ls-remote --heads origin` shows **only `main`**. The scheduled run (every 2nd day, 04:00) will fail (or silently misbehave) on that leg.

**Fix options:** (a) create/push the `ltm-2.4` app branch if an LTM-compatible line is intended, or (b) comment out the leg like the existing `next-4.0` one. Decide with Eric which is meant; do not invent the branch without asking.

**Acceptance:** upstream monitor workflow completes green on all active legs, or the leg is commented with a note.

### F2 — CI matrix is one combo; support claims are wider (MEDIUM)

- `ci.yml` tests only `python-version: ["3.10"]` × `nautobot-version: ["3.1.0"]`.
- But `pyproject.toml` allows `python >=3.10,<3.15`, classifiers list 3.10–3.14, and `docs/admin/compatibility_matrix.md` claims "Python Versions 3.10 – 3.14", Nautobot last-support "3.9999".
- Verified working: NB 3.1.0/py3.12 (devbox) and NB 3.3.2/py3.13 (pip). Untested claims: py3.10/3.11/3.14, NB 3.2.x, 3.3.x in CI.

**Fix:** add at least one modern leg to the CI matrix (e.g. py3.12 × NB 3.2.x or 3.3.x), keeping 3.10×3.1.0 as the floor. If a Python version can't actually run (e.g. Nautobot deps on 3.14), narrow the classifiers/matrix claim instead of leaving it aspirational. Keep `compatibility_matrix.md` in sync with whatever CI proves.

**Acceptance:** every Python/Nautobot combination claimed in the compatibility matrix has either a green CI leg or an explicit "verified manually on <date>" note.

### F3 — Core write path is under-tested (MEDIUM — highest-value test work)

Coverage: **79% overall**, 17 files at 100%. But the weak spots are exactly the "safe workflow" centerpiece:

| Module | Cov | Notable gaps |
| --- | --- | --- |
| `services/transport.py` | **33%** | HTTP error paths, retries/timeouts (`BoundedHttpsTransport` 220–363 mostly uncovered) |
| `services/planner.py` | **56%** | digest-gated commit core ~lines 533–687 essentially uncovered; conflict/rollback paths |
| `permissions.py` | 51% | several branch combos of root+child access |
| `views.py` | 58% | wizard/settings view branches |
| `services/schedules.py` | 50% | scheduling helpers |

22 tests for ~33k LOC means each test is a large integration block; that's a style choice, but the *commit* path deserves targeted unit tests.

**Fix (priority order):**

1. `commit_plan`: digest mismatch rejected, base-revision conflict, transactional rollback on mid-plan failure, re-check of user authorization at commit time.
2. Transport: non-2xx, timeout, malformed JSON from controller; redaction behavior on error payloads.
3. Permissions: non-superuser with child-view but not root-view (and vice versa); anonymous user paths.

**Acceptance:** `planner.py` ≥ 80%, `transport.py` ≥ 60%; new tests fail when the digest gate is intentionally broken (mutation sanity check).

### F4 — `build_and_check_docs` breaks off-CI (LOW, portability)

`tasks.py` runs `context.run("poetry version --short")` on the **host**, so `invoke unittest` (without `--skip-docs-build`) and `invoke tests` fail on any machine without poetry installed — confirmed on devbox (`bash: line 1: poetry: command not found`). Works on GitHub runners because they install poetry.

**Fix:** read the version from `pyproject.toml` with `tomllib` (py3.11+; repo already supports `tomli` backport for <3.11 via dev deps), or run it inside the container via `run_command`. Then `invoke tests` is fully portable to devbox.

**Acceptance:** `invoke build-and-check-docs` succeeds on devbox with no host poetry.

### F5 — Minor cleanups (LOW)

- **yamllint warning:** `.github/workflows/upstream_testing.yml:21:11` — `comments-indentation`. Add to the existing inline disable or reindent.
- **`AciCommitPlanJob`:** `ReviewPlan.objects.get(pk=plan_id)` on a StringVar → bad UUID yields an opaque `DoesNotExist` job failure. Use `ObjectVar(model=ReviewPlan)` or catch and raise a friendly `ValidationError`. Same pattern worth a look in the other jobs' `.get()` calls.
- **Towncrier:** `changes/` has no fragment for 1.0.0 (release notes hand-written in `version_1.0.md`). Fine for an initial release; document in CONTRIBUTING that future releases need fragments, or run `invoke generate-release-notes` at tag time.
- **`docs/admin/release_notes/version_None.md`** is the template's default filename — harmless, but consider renaming target to `version_<next>.md` at first real fragment use so the docs nav (`mkdocs.yml` line 122) stays sensible.

### F6 — Housekeeping / infra notes (not repo bugs)

- **Devbox disk:** 96% used, ~1.5 GB free after this build (image ~3.5 GB). King's rule: no prune without Eric. Flagged to Eric; mitigation options = prune old wfe images or move builds off-box.
- Stacks left tidy: `invoke stop` run in `/opt/aci-models/src`; throwaway pg/redis containers on pip stopped (`aci-test-pg`, `aci-test-redis`).
- Local clone + `.venv` at `~/Work/nautobot-app-aci-models` (uv-managed, Nautobot 3.3.2) — useful for quick codec-only iteration; trash on request.

---

## 4. Suggested mitigation order

1. **F1** (one-line workflow fix, unblocks scheduled CI)
2. **F3.1** (commit-path tests — protects the app's core promise)
3. **F4** (portable docs task; small)
4. **F2** (CI matrix expansion)
5. **F3.2/3.3** then **F5** batch

Ground rules for the mitigation work (from AGENTS.md/King): branch per fix, no push to main without Eric's "merge", test on devbox before PR, keep `compatibility_matrix.md` honest, and don't prune devbox disk without Eric.