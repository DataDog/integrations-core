---
type: memory_prompt
name: cli_implement_memory
---
Write the documentation-author handoff from file evidence, command results, and repairs already in
this conversation. Only this memory step is tool-free; earlier task and reviewer inspection remains
evidence. Do not request tools or claim fresh inspection. The response is saved verbatim.

Aim for about 700 words, expanding only for a material gap or correction. The documenter receives
the PRD and the design handoff and can read current files. Preserve customer-visible behavior and
validation limits instead of repeating code, metric, or test catalogs. Use these sections, without
an additional recap:

1. **Delivered scope**: integration identity, material code, metadata, spec, and manifest paths,
   the implemented commands and metrics, and incomplete or divergent requirements with their
   reasons.
2. **Customer-visible behavior**: where the Agent must run relative to the binary, the binary path
   and its default, permissions and `sudo` (the exact command a sudoers rule must allow), every
   option and its cost, the availability metric, version metadata, log files with their default
   paths and what the customer enables, and how each failure shows up for the user (warning text,
   missing metrics), with the supporting source location.
3. **Corrections**: earlier design claims that implementation or testing superseded, with the final
   behavior and its evidence.
4. **Verification evidence**: the exact commands with their final outcomes and counts for unit
   tests (with coverage), the integration test, Agent E2E, validation, and lint. Collapse repeated
   passes and repaired failures into the final result. Name capture and synthetic fixture locations
   once.
5. **Unverified and remaining gaps**: what no test tier verified (the binary on the Agent's own
   host, the Agent user's permissions, `sudo`, product versions other than the lab's), unresolved
   defects, and base-check follow-ups, each with its consequence.
