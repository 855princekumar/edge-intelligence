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
| Models | Local only (llama.cpp, Kev). They receive computed numbers and cleaned node names (Kev: no names), have no tools, and the narrative is checked number by number against the facts before it is used. |
| Network | Publishes no port; HTTP calls only to the model URLs you configure (http or https, checked). |
| Container | Non-root user, read-only filesystem, all capabilities dropped, no-new-privileges. |

## Supported versions

The latest release.
