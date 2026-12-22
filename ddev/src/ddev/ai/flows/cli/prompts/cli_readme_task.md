---
type: prompt
name: cli_readme_task
---
Document the implemented CLI integration for **${integration}** and prepare its human handoff.

## PRD

${prd}

## Design handoff

${cli_design_memory}

## Implementation and tests handoff

${cli_implement_memory}

Read the README if present, plus the current runner, parsers, check, metadata, spec and generated
example, and tests. Reconcile every claim with those sources, because testing may have repaired or
reduced the original design.

Create the README if missing; otherwise replace the scaffold placeholders. Use the standard
structure: Overview; Setup with Installation, Configuration, and Validation; Data Collected with
Metrics, Events, and Service Checks; Troubleshooting; and reference-link style.

In the reviewer summary, identify the evidence checked and unresolved claims without repeating the
README or the handoffs.
