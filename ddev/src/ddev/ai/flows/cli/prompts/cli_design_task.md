---
type: prompt
name: cli_design_task
---
Research and design the CLI integration for **${integration}**.

## PRD

${prd}

Apply your standing CLI-integration design contract to these inputs: start the lab, check every
required PRD item against the real binary, capture the outputs the check will parse, design the
check, discard the captures the design does not use, and stop the lab.

Before declaring the design ready, confirm that:

- every required PRD item has a command with a success capture, or is marked unsupported with
  evidence;
- every failure the design handles differently has an error capture, or is a recorded gap;
- the capture folder holds exactly the captures the design uses;
- the lab is stopped.

Resolve required evidence gaps, or call `stop_flow` as your design contract describes.

If every required behavior has a well-supported, implementable contract, the entire final response
must be exactly:

Design status: READY

Do not append a design report, tables, implementation plan, or handoff to this response.
