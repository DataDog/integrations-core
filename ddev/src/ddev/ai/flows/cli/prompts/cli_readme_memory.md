---
type: memory_prompt
name: cli_readme_memory
---
Write the final human-review handoff from file reads, command results, and repairs already in this
conversation. Only this memory step is tool-free; earlier task and reviewer tools were available.
Do not request tools or claim fresh inspection. The response is saved verbatim.

Aim for about 600 words, expanding only to preserve a material unresolved issue. Use material file,
source, and run-log locations instead of restating the PRD, earlier handoffs, README, or catalogs.
Use these sections, without an additional recap:

1. **Delivered scope**: integration identity, README and material paths, implemented scope, and
   incomplete or divergent requirements. Summarize README changes and customer-visible
   limitations.
2. **Corrections and evidence**: final decisions that supersede earlier claims, with supporting
   file or source locations and any unresolved official references.
3. **Validation results**: the final unit (with coverage), integration, Agent E2E, validation, and
   lint outcomes with counts, attributed to the earlier phase. Keep failed, skipped, unavailable,
   and unrun work explicit, and say what no tier verified. Distinguish captured from synthetic
   fixtures by location.
4. **Human follow-up**: unresolved defects, assumptions, missing evidence, base-check follow-ups,
   and the next steps before review: open a draft PR from the PR template, choose the QA label, and
   add the changelog entry once the PR number exists.
