# ADR-0011: Retain strategy source revisions in each release installation

Status: Accepted

Date: 2026-11-18

## Context

The API admits Backtests and a separate worker executes their Runs. Editing a
mounted Python file between those operations can change what the worker executes.
The release also needs to upgrade its examples independently of private files.

## Decision

Ship reference examples with each release. Give the installation a persistent
private folder and activate edits through an explicit reload. The API records
accepted source bytes and current private versions in one local SQLite transaction.
Workers mount the archive read-only and resolve the submitted strategy ID and
version there. The archive also retains shipped examples under their declared
versions. The installation backup includes the archive and editable files.

## Consequences

Private edits and deletions can proceed while Runs are queued. An unreadable or
invalid file leaves its last accepted revision available on a compatible engine.
The archive grows with accepted revisions. A revision captures one builder file.
The installed engine, libraries and market data can change separately.

## References

- [Strategy identity and copying](../contracts/backtests.md#strategy-identity-and-copying)
- [Release strategy authoring](../../backtester/STRATEGIES.md#release-installations)
