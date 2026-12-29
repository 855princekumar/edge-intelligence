# Security

## Reporting a problem

Please report security problems privately through GitHub's **Report a
vulnerability** (the Security tab of this repository), not in a public issue.
Expect a first answer within a few days.

## What the engine can and cannot do

| | |
| --- | --- |
| Database | Reads only: a SELECT-only account on named columns (docs/DEPLOY.md), sessions set read only, named columns selected. It never reads node passwords, addresses, logins or user data. |
| Nodes | No access at all: no SSH, no network connection to them. |
| EdgeShell | No write. EdgeShell reads the report from it, with a bearer token (32+ characters, compared in constant time). |
| Tokens | Two, each for one job: `EI_API_TOKEN` reads reports and changes settings; `EI_INGEST_TOKEN` only adds readings. After 10 wrong tokens from one address within 5 minutes, that address gets HTTP 429 until the window passes (`EI_AUTH_MAX_FAILURES`, `EI_AUTH_WINDOW_S`). |
| Settings | The web view changes rules, detectors, ML, windows and branding only; every change is checked as at start. Sources, model URLs and secrets cannot be set from it, and secrets are refused in the config file. |
| Ingest | JSON only, at most 2 MB and 5000 readings, every field type-checked, node names cleaned; a bad batch is refused whole. |
| Report | The HTML report has no script and is served under a policy that allows none (`default-src 'none'`). |
| Plugins | Only installed packages, by entry point name; never a file picked up from a folder. |
| Models | Local only (llama.cpp, Kev). They receive computed numbers and cleaned node names (Kev: no names), have no tools, and the narrative is checked number by number against the facts before it is used. |
| Network | The server compose file publishes no port; the Pi one binds to localhost only (a TLS proxy or the VPN in front). HTTP calls go only to the model URLs you configure (http or https, checked). |
| Container | Non-root user, read-only filesystem, all capabilities dropped, no-new-privileges. |

## Security testing

Every pull request runs edge-redteam's web pack and the shared OWASP ZAP baseline against a disposable
copy of the app, and every version tag needs `docs/audits/X.Y.Z.md` with `Open confirmed findings: 0`.
What is tested, the real results and the findings: [docs/SECURITY-TESTING.md](docs/SECURITY-TESTING.md).

## Supported versions

The latest release.
