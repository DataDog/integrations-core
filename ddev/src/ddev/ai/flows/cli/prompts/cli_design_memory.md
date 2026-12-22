---
type: memory_prompt
name: cli_design_memory
---
Write the implementation handoff from the captures, research, and tool results already in this
conversation. Only this memory step is tool-free; use earlier task evidence without claiming fresh
inspection. The response is saved verbatim. The preceding READY message is a readiness signal; if a
required contract is still too uncertain to implement, write BLOCKED with the evidence gap and
correction.

The next agents receive the PRD separately and have no lab: they work only from this handoff and the
captures. State each decision once; distinguish binary observations, vendor facts, design choices,
and assumptions. When later evidence corrected an earlier claim, state only the replacement.

Use these four sections, without an additional recap:

1. **Status, scope, and open items**: READY or BLOCKED; display name, metric namespace,
   local-state or network-client and what it means for where the Agent runs, the product and
   binary version captured, the other targeted versions with the image tag the lab can run each
   with, unsupported or partial requirements with their evidence, assumptions,
   and blockers.
2. **Commands and captures**: the absolute path of the capture folder, then for each command its
   id, the words of its argv that come from a setting (the exact words are in each capture's
   `.meta.json`), why its output mode was chosen, the shape checks its parser needs, its failure policy, and the id and case of each of its
   captures. Name the failures that have no capture.
3. **Metrics and options**: naming, type, unit, and tag rules once, then the mapping from each
   command's fields to metrics with their submission type, metadata backend type, unit, tags, and
   zero or absent behavior; the availability metric and what 1 and 0 mean; version metadata. List
   each option with its user need, default, and whether it is a trusted-provider path. State the
   environment the check must set explicitly, if any. For each log file the PRD asks for: its
   default path, what the customer enables, its format, and the logs `source`.
4. **Test plan**: the lab container that holds each binary and the program's path inside it, the
   Compose project and file, the metrics and tag values the lab produces deterministically, the
   timing-dependent ones, the failure cases with their capture ids or the synthetic input they
   need, and the `DD_LOG_<N>` mount of each log file the lab writes.
