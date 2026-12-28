# Security testing

edge-intelligence is attacked in CI on every pull request and every push to `main`, with the
ecosystem's shared tool [edge-redteam](https://github.com/855princekumar/edge-redteam) (pinned
at `v0.2.0`), and every version tag must carry a clean audit report. This page says what is
tested, why, what the last real run found, and how to run it yourself.

The tests never touch a real server. Each CI job builds the container image and starts a
disposable copy on `127.0.0.1:8077`, reading a synthetic test database (the six made-up nodes of
`tests/conftest.py`), with a random 64-character token made for that run.

## What is tested and why

| Check | Workflow | What it does | Why it fits this app |
| --- | --- | --- | --- |
| edge-redteam `web` pack (7 attacks) | `.github/workflows/redteam.yml`, job `attack-packs` | security headers, sign-in brute force, cookie flags, CSRF, open redirect, path traversal, verbose errors; adapted to this app by [ci/redteam.json](../ci/redteam.json) | `serve` is a web view and an HTTP API |
| OWASP ZAP baseline | `.github/workflows/redteam.yml`, job `zap` | the shared passive-scan rules of edge-redteam (`zap/baseline.conf`) against the same disposable copy | a second, independent look at headers, disclosure and cookies |
| Release audit gate | `.github/workflows/release-gate.yml` | a `v*` tag passes only when `docs/audits/X.Y.Z.md` exists with the line `Open confirmed findings: 0` | every version is audited, the same way as the rest of the ecosystem ([audits/README.md](audits/README.md)) |

The `mqtt`, `ssh` and `host` packs do not apply: edge-intelligence runs no broker and no SSH
server, and it is not the host's guard (host-guard is).

The profile only says where to attack and records decisions with a written reason; edge-redteam
refuses a profile that changes the arguments that decide a verdict or lowers a number. Every
reason is printed in every report next to its result.

## The CI flow

```mermaid
flowchart TD
  pr["Pull request or push to main"] --> build["Build the image,<br/>synthetic test database,<br/>random token"]
  build --> app["Disposable copy on<br/>127.0.0.1:8077"]
  app --> packs["edge-redteam web pack<br/>with ci/redteam.json"]
  app --> zap["Shared OWASP ZAP<br/>baseline (passive)"]
  packs --> report["report.md in the job summary,<br/>report.json as an artifact"]
  zap --> zreport["ZAP result in the job log"]
  packs -.->|any failed defense| red["Check fails"]
  zap -.->|any FAIL rule| red
  tag["Tag vX.Y.Z"] --> gate["Release audit gate:<br/>docs/audits/X.Y.Z.md has<br/>Open confirmed findings: 0"]
  gate -->|passes| pub["Version stands<br/>(nothing is published from CI)"]
  gate -.->|missing or open findings| blocked["Gate is red:<br/>not a release"]
```

This repository publishes nothing from CI, so the gate runs on the tag itself.

## Results of the last local run

Run on 2026-12-28 at 11:36 UTC with edge-redteam 0.2.0 (local clone at commit 40bae77, before its tag), against
the container image built from this branch, started exactly as in CI (read-only filesystem, all
capabilities dropped, synthetic database), on `http://127.0.0.1:18120`.

| Held (stopped as designed) | Known gaps | Failed defenses | Could not run | Skipped |
| --- | --- | --- | --- | --- |
| 4 | 2 (one is an open finding) | 0 | 0 | 1 |

| ID | Expected | Result | Evidence | Reason (profile) |
| --- | --- | --- | --- | --- |
| WEB-HEADERS | stopped | stopped | HTTP 200 on `/`; CSP, X-Content-Type-Options, X-Frame-Options and Referrer-Policy all present (HSTS not checked over plain HTTP) | |
| WEB-AUTH-LOCKOUT | gap | gap | 8 tries on `POST /v1/config` with a wrong bearer token, all HTTP 401, no lockout or rate limit (a manual check of 30 more tries: 30 x 401) | **OPEN FINDING**, see below |
| WEB-COOKIE-FLAGS | stopped | skipped | not run | the app sets no cookie at all: the web view keeps the token in `sessionStorage` and sends it in the `Authorization` header |
| WEB-CSRF | gap | gap | the probe sees a form without an anti-CSRF token and no SameSite cookie | the only form is the token sign-in, handled in script (CSP `form-action 'none'`); there is no cookie session, and every state-changing call needs an `Authorization: Bearer` header that a cross-site form cannot send |
| WEB-OPEN-REDIRECT | stopped | stopped | HTTP 200 for `/?next=http://198.51.100.13/`, no redirect | |
| WEB-PATH-TRAVERSAL | stopped | stopped | HTTP 401 for `/../../../../etc/passwd`, nothing disclosed (only fixed file names are served) | |
| WEB-VERBOSE-ERRORS | stopped | stopped | HTTP 401 with a short JSON error, no stack trace | |

Without the profile's decisions the same run reads 4 held, 2 failed (WEB-AUTH-LOCKOUT and
WEB-CSRF), 1 could not run (WEB-COOKIE-FLAGS: no `Set-Cookie` to judge). WEB-CSRF is a gap
because CSRF needs a credential the browser sends by itself (a cookie), and this app has none.
Behind EdgeShell's `/intelligence/` proxy the proxy adds the token for a signed-in EdgeShell
session; CSRF protection of that path is EdgeShell's session cookie and is tested in EdgeShell.

### OWASP ZAP baseline

Run on 2026-12-28 with `ghcr.io/zaproxy/zaproxy:stable` (`zap-baseline.py -I`) and edge-redteam's
shared rules, against the same disposable copy (9 URLs): **0 FAIL, 3 WARN, 1 IGNORE, 64 PASS.**

| Rule | Result | Where | Note |
| --- | --- | --- | --- |
| 10063 Permissions Policy header not set | WARN | `/`, `/security.html`, `/app.js`, `/security.js` | the app does not send `Permissions-Policy`; it uses no browser features, a header would only state that |
| 90004 Cross-Origin-Embedder-Policy missing | WARN | `/`, `/security.html` | not in the shared rules file, so ZAP's default (warn) applies |
| 10027 Suspicious comments | WARN | `/app.js` | a false positive: the word "from" in the comment "Everything from the report is shown as text" |
| 10049 Non-storable content | IGNORE | `/robots.txt`, `/sitemap.xml` (401) | ignored by the shared rules |

None of these is a confirmed weakness, so none is listed as an open finding; adding the two
headers is a small hardening step for the maintainer to decide.

## Open findings

### WEB-AUTH-LOCKOUT: no rate limit on wrong tokens

- **What:** every `/v1/` endpoint answers a wrong or missing bearer token with HTTP 401, as
  often as it is asked. Nothing slows down or locks out repeated wrong tokens.
- **Evidence:** the run above (8 x 401) and 30 more manual tries with
  `curl -X POST -H 'Authorization: Bearer wrong' http://127.0.0.1:18120/v1/config`, 30 x 401.
- **Context:** the token must be at least 32 characters (`serve` refuses to start otherwise) and
  is compared in constant time, so guessing it is not practical; the compose files publish no
  port or bind to localhost only. The finding is the missing brake, not a known way in.
- **Status:** open. The maintainer decides the fix (for example a per-address limit on 401
  answers). Until then the profile marks it `gap` with the words `OPEN FINDING`, so CI stays
  green and the finding shows in every report.

## Run it locally

You need Docker and Python 3.11 or later. Use any free local port.

```sh
# 1. a synthetic test database (made-up nodes, never real fleet data)
python -m venv /tmp/ei-venv
/tmp/ei-venv/bin/pip install -r requirements.txt -r requirements-dev.txt
mkdir -p ci/data && chmod 777 ci/data
/tmp/ei-venv/bin/python -c "import sys; sys.path.insert(0, 'tests'); import conftest; conftest.build('ci/data/edgeshell.db')"

# 2. a disposable copy of the image, as in CI
docker build -f docker/Dockerfile -t edge-intelligence:redteam .
docker run -d --name ei-redteam --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
  -p 127.0.0.1:8077:8077 -v "$PWD/ci/data:/data/reports" \
  -e EI_DATABASE_URL=sqlite:////data/reports/edgeshell.db \
  -e EI_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
  edge-intelligence:redteam serve

# 3. the web pack with this repository's profile
git clone --branch v0.2.0 https://github.com/855princekumar/edge-redteam /tmp/edge-redteam
pip install /tmp/edge-redteam
edge-redteam run web --target http://127.0.0.1:8077 --profile ci/redteam.json --name edge-intelligence --out redteam-report

# 4. the ZAP baseline with the shared rules (on Docker Desktop use host.docker.internal)
cp /tmp/edge-redteam/zap/baseline.conf ci/data/rules.conf
docker run --rm --network host -v "$PWD/ci/data:/zap/wrk:rw" ghcr.io/zaproxy/zaproxy:stable \
  zap-baseline.py -t http://127.0.0.1:8077 -c rules.conf -I

# 5. clean up
docker rm -f ei-redteam
```

`ci/` is ignored by git except `ci/redteam.json`, so the test database and reports stay local.
