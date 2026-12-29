# Release audits

Every release of edge-intelligence needs a security audit report here, named for the version:
`docs/audits/X.Y.Z.md` (for the tag `vX.Y.Z`). The report must contain this exact line, on a
line of its own:

```
Open confirmed findings: 0
```

The release gate (`.github/workflows/release-gate.yml`, which calls edge-redteam's shared
`release-audit.yml`, pinned by tag) runs on every `v*` tag and fails when the file is missing or
the line is not there. It is the same rule host-guard and the other repositories of the
ecosystem follow.

## What an audit report holds

- the version and the date;
- what was tested: the edge-redteam packs and their results (the `report.json` of the
  `Red team` workflow, or a local run, see [../SECURITY-TESTING.md](../SECURITY-TESTING.md)),
  the ZAP baseline result, and any manual review;
- every finding, with its evidence and what was done about it (fixed, with the commit; or why
  it is accepted);
- the line `Open confirmed findings: 0` only when nothing confirmed is left open.

A finding that is still open means the version is not released until it is fixed or written up
as accepted with a reason.

No report exists for releases made before this gate was added (0.3.0 and earlier); they were
not audited this way and none is written for them after the fact.
