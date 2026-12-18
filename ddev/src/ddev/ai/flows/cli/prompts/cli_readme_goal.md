---
type: goal
name: cli_readme_goal
---
Read the README against the current runner, parsers, check, metadata, spec and generated example,
tests, and the phase handoffs. The goal is met only when customer-facing claims match implemented
behavior and official evidence.

Confirm that the README:

- preserves the standard structure and contains no scaffold instructions or invented or dangling
  links;
- says where to install the Agent relative to the binary, the binary path option and its default,
  the permissions the Agent user needs, and, when `sudo` is supported, the exact sudoers rule for
  the command the check runs;
- documents only options that exist in the spec, with their real defaults and costs;
- links to metadata.csv instead of duplicating it, describes the availability metric, and states
  that no service checks exist;
- when spec.yaml has a `logs` example, documents log collection with `logs_enabled`, what the
  customer enables so the product writes the file, read permission, and the configuration block;
- covers troubleshooting for the failures the check actually reports;
- states only limitations a user must act on or would otherwise misread, briefly, without
  internals, test results, tested versions, or validation status;
- does not claim release availability, compatibility, or E2E success beyond actual evidence;
- is comparable in length and depth to two or three named sibling integration READMEs (state their
  approximate word counts); flag it when it is substantially longer.

The handoff must preserve known command failures, unrun test tiers, what no tier verified,
assumptions, incomplete PRD requirements, and targeted human follow-up. Missing official URLs may
use plain product text; they must not be fabricated. Return concrete corrections for any mismatch.
