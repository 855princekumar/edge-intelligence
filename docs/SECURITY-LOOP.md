# The security loop (0.3.0)

On a server watched by [host-guard](https://github.com/855princekumar/host-guard), edge-intelligence
reads host-guard's export every run and turns it into decisions that are written down and that
nobody has to take on trust.

```mermaid
flowchart LR
    H[host-guard, root: status export] -->|read only| R[1. rules: findings with evidence]
    R --> MEM[(memory, 0.4.0: 3 closest past cases<br/>and how they ended)]
    MEM -->|context, numbers masked| L[2. local language model: one action from the finding's own list]
    R --> L
    L --> K[3. Kev: take it now?]
    K --> P{fixed policy}
    P -->|raise alert, unless host-guard's mail log<br/>shows it mailed this item| A[host-guard intel inbox]
    P -->|ban or hold, only if Kev agrees| A
    P -->|update, backups, settings| W[waits for an administrator]
    A --> H2[host-guard checks again and runs it]
    R & L & K & P --> LOG[(audit log: security-audit.jsonl<br/>with the cited past cases)]
    LOG -->|each decision remembered| MEM
    LOG --> UI[/security.html, GET /v1/security/]
```

## What it finds

| Finding | From host-guard | Actions it may propose |
| --- | --- | --- |
| The export is older than 2 hours | `generated` | raise an alert |
| An address banned in 2 jails at once, or in 3 runs of the last day (public addresses only) | `jails` | ban the address (longer), raise an alert |
| A critical or high vulnerability with a fix | `advisories` | apply the update (administrator), raise an alert |
| A due fix whose sources are failing | `advisories`, `sources` | hold the update, raise an alert |
| A critical or high vulnerability with no fix yet | `advisories` | raise an alert |
| An open problem (backups and restore tests first; bans are events, not problems) | `open_problems` | check backups or review settings (administrator), raise an alert |
| A reboot is needed for installed updates | `reboot_needed` | review (administrator) |

## Who decides what

1. **Rules** write each finding with its evidence: the numbers and the part of the export they came from.
2. **The language model** (llama.cpp, `EI_LLM_URL`, optional) recommends one action from that finding's
   list and says why. Its answer is used only when the action is on the list and every number in it is in
   the evidence; otherwise the rule's recommendation is used, and the log says so.
3. **Kev** (`EI_KEV_URL`, optional) answers "should this action be taken now?" with a probability.
4. **The policy, fixed in code**, decides:

| Action | Taken without a person |
| --- | --- |
| raise an alert | always (it changes nothing) |
| ban an address, hold an update | only when Kev agrees (0.6 or more); without Kev they wait for an administrator |
| apply an update, check backups, review settings | never |

One decision a day per finding. Every decision is appended to `security-audit.jsonl` in the reports
folder with the finding, evidence, source, recommendation and who wrote it, Kev's answer, the verdict,
its reason and the result.

## The source is checked before it is believed

host-guard's export must be a regular file (never a link), at most 8 MB, JSON, carrying host-guard's
`generated` time, and recent. Anything else is reported as the run's problem and nothing is decided.

The export is read as host-guard writes it: `generated` in epoch seconds (an ISO time is accepted
too), the bans under `gui.jails`, and advisory tiers named `Critical`, `Moderate` and `Low`. 0.3.0
expected a text time and refused every real export ("host-guard status time is not readable"), so it
decided nothing on a real server; 0.4.0 fixes it and tests against an export of that exact shape.

## Actions go through host-guard

An action that is taken is one small JSON file in host-guard's intel inbox (`EI_HOSTGUARD_INBOX`). host-guard,
as root, checks it again and runs only: **ban** (one public address, in its own jail, at most a few a day),
**hold** (a known advisory id) and **alert** (a mail). Each is mailed to the administrators with how to undo it.

No alert is sent for what host-guard has already mailed itself (an advisory with or without a fix, an
open problem, a pending reboot): those decisions are logged as "recorded only", so the administrators
get one mail per problem, from host-guard. Alerts are sent for what only this loop sees: host-guard's
export going stale, an address that keeps coming back.

## Past cases (0.4.0)

Before a finding is decided, the memory layer ([MEMORY.md](MEMORY.md)) looks up its 3 closest past
cases (0.4.1: only real precedents: at least an hour old, never the item being decided or this loop's
earlier decisions on it, and only cases whose outcome says how they ended): host-guard's earlier problems and advisories, EdgeShell's alerts and tickets, and this loop's
own earlier decisions, each with how it ended. They go into the audit row (`similar`) and, numbers
masked, to the language model as context only: its answer is still checked against the finding's own
action list and evidence. The decision is then remembered as a case itself.

| Setting | Default | |
| --- | --- | --- |
| `EI_HOSTGUARD_STATUS` | `/hostguard/status.json` | host-guard's export (mount `/var/lib/host-guard-export` read only) |
| `EI_HOSTGUARD_INBOX` | `/hostguard-inbox` | host-guard's intel inbox (a folder the container can write, nothing else) |

## See it

`/security.html` in the web view (in EdgeShell: Insights, Open edge-intelligence, Security), or
`GET /v1/security` with the API token.
