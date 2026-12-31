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

Run on 2026-12-29 at 08:10 UTC with edge-redteam 0.2.0 (local clone at commit 5669943, before its tag), against
the container image built from this branch, started exactly as in CI (read-only filesystem, all
capabilities dropped, synthetic database), on `http://127.0.0.1:18120`.

| Held (stopped as designed) | Known gaps | Failed defenses | Could not run | Skipped |
| --- | --- | --- | --- | --- |
| 5 | 1 | 0 | 0 | 1 |

| ID | Expected | Result | Evidence | Reason (profile) |
| --- | --- | --- | --- | --- |
| WEB-HEADERS | stopped | stopped | HTTP 200 on `/`; CSP, X-Content-Type-Options, X-Frame-Options and Referrer-Policy all present (HSTS not checked over plain HTTP) | |
| WEB-AUTH-LOCKOUT | stopped | stopped | 12 tries allowed on `POST /v1/config` with a wrong bearer token: 10 x HTTP 401, then HTTP 429 with `Retry-After: 300` | fixed in this change, see below |
| WEB-COOKIE-FLAGS | stopped | skipped | not run | the app sets no cookie at all: the web view keeps the token in `sessionStorage` and sends it in the `Authorization` header |
| WEB-CSRF | gap | gap | the probe sees a form without an anti-CSRF token and no SameSite cookie | the only form is the token sign-in, handled in script (CSP `form-action 'none'`); there is no cookie session, and every state-changing call needs an `Authorization: Bearer` header that a cross-site form cannot send |
| WEB-OPEN-REDIRECT | stopped | stopped | HTTP 200 for `/?next=http://198.51.100.13/`, no redirect | |
| WEB-PATH-TRAVERSAL | stopped | stopped | HTTP 401 for `/../../../../etc/passwd`, nothing disclosed (only fixed file names are served) | |
| WEB-VERBOSE-ERRORS | stopped | stopped | HTTP 401 with a short JSON error, no stack trace | |

Without the profile's decisions the same run reads 5 held, 1 failed (WEB-CSRF), 1 could not run (WEB-COOKIE-FLAGS: no `Set-Cookie` to judge). WEB-CSRF is a gap
because CSRF needs a credential the browser sends by itself (a cookie), and this app has none.
Behind EdgeShell's `/intelligence/` proxy the proxy adds the token for a signed-in EdgeShell
session; CSRF protection of that path is EdgeShell's session cookie and is tested in EdgeShell.

### OWASP ZAP baseline

Run on 2026-12-28 with `ghcr.io/zaproxy/zaproxy:stable` (`zap-baseline.py -I`) and edge-redteam's
shared rules, against the disposable copy built before the fix below (9 URLs; the fix changes only how
wrong tokens are answered, and ZAP sends none): **0 FAIL, 3 WARN, 1 IGNORE, 64 PASS.**

| Rule | Result | Where | Note |
| --- | --- | --- | --- |
| 10063 Permissions Policy header not set | WARN | `/`, `/security.html`, `/app.js`, `/security.js` | the app does not send `Permissions-Policy`; it uses no browser features, a header would only state that |
| 90004 Cross-Origin-Embedder-Policy missing | WARN | `/`, `/security.html` | not in the shared rules file, so ZAP's default (warn) applies |
| 10027 Suspicious comments | WARN | `/app.js` | a false positive: the word "from" in the comment "Everything from the report is shown as text" |
| 10049 Non-storable content | IGNORE | `/robots.txt`, `/sitemap.xml` (401) | ignored by the shared rules |

None of these is a confirmed weakness, so none is listed as an open finding; adding the two
headers is a small hardening step for the maintainer to decide.

## Open findings

None. The one finding of the first run is fixed:

### WEB-AUTH-LOCKOUT: no rate limit on wrong tokens (fixed)

Found 28 Dec 2026 by the red team, fixed in the same change.

- **Before:** every `/v1/` endpoint answered a wrong bearer token with HTTP 401, as often as it
  was asked. Run of 2026-12-28 11:36 UTC: 8 tries, 8 x 401, result `failed` (held as a gap
  marked OPEN FINDING); 30 more manual tries with
  `curl -X POST -H 'Authorization: Bearer wrong' http://127.0.0.1:18120/v1/config`: 30 x 401.
- **Fix** (`edge_intelligence/authlimit.py`): after 10 failed token checks from one client
  address within 5 minutes, every request from that address that needs a token, even with the
  right token, is answered HTTP 429 with `Retry-After` and a JSON error, until the oldest of
  those failures is older than the window. Only a request that sends a wrong `Authorization`
  header counts; a request without one (the web view asking whether a proxy signed it in) and a
  successful request never count. The comparison stays constant-time. Memory is bounded:
  expired entries are dropped and at most 4096 addresses are tracked. Both tokens
  (`EI_API_TOKEN`, `EI_INGEST_TOKEN`) are covered. Settings: `EI_AUTH_MAX_FAILURES` (default 10)
  and `EI_AUTH_WINDOW_S` (default 300).
- **After:** run of 2026-12-29 08:10 UTC with `attempts` raised to 12 in the profile: 10 x 401,
  then 429 (`Retry-After: 300`), result `stopped`. Tests: `tests/test_authlimit.py`.
- **Behind a proxy:** the app has no trusted-proxy setting, so the limit is keyed on the direct
  peer address. Behind EdgeShell's `/intelligence/` proxy that is the proxy itself: the limit is
  per proxy, and EdgeShell's own sign-in gate is the first line. The same holds for Docker's
  port publishing, where the peer can be the bridge gateway. A flood of wrong tokens through a
  proxy can therefore hold back that proxy's requests for up to the window.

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

## edge-redteam 0.3.0

- The web pack against the web view now includes the injection attacks (SQL error disclosure,
  reflected script, template injection, encoded path traversal).
- `image-secrets` builds the image and scans every layer with TruffleHog (verification off, so
  nothing is sent anywhere); only a match outside third-party files fails it. The 0.4.0 image, by
  hand on 1 January 2027: 20 matches, all in third-party files (package lists, Python libraries),
  none in edge-intelligence's own files or the model folder.

