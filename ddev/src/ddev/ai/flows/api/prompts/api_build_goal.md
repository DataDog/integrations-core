---
type: goal
name: api_build_goal
---
Evaluate the complete target integration, not only the last edits. Read its
client/helpers, check, metadata.csv, spec, generated models/example, manifest, and the READY
design contract.

Use the design handoff to locate relevant decisions and evidence, not as proof of API behavior.
Verify consequential request fields and metric semantics against the relevant portion of cited
vendor sources and current files. A supported correction to the design is valid; repeating its
mistake is not.

Review recorded command output before rerunning checks. Reuse results when the exact command,
scope, outcome, and tested file/environment state are established and still relevant. A summary
claim alone is insufficient. Rerun affected checks after relevant changes or when evidence is
missing or inconsistent; a new reviewer is not itself a reason to repeat a command. Keep recorded
environment failures explicit and retry only after a relevant change or evidence of a transient
failure. Reusing a failure never turns an unverified tier into a pass.

The goal is met only when:

- the implemented subset is explicitly traceable to validated PRD requirements and any omitted
  requirement is honestly reported;
- a focused custom client wraps self.http, with `AGNOSTIC_HTTP_CLIENT = True` on the check and
  `datadog-checks-base>=38.11.0` required, and owns exact request, response, pagination, polling,
  and download behavior without a second HTTP stack;
- authentication uses the shared HTTP options (`headers`, `auth_token`, `username`/`password`, and
  their template overrides), with no custom credential option, unless the official API requires a
  product-specific login or token flow;
- vendor records are validated once at the client or collector boundary; collectors work with the
  validated data and do not re-check field types at every use;
- check orchestration, joins, tags, values, failures, and metric submission semantics satisfy the
  requirements and verified API behavior, with justified departures from the design recorded;
- metadata names follow one consistent naming scheme and match every emitted metric's name,
  units, and backend type;
- manifest.json satisfies applicable repository guidance, has no instructional placeholders,
  matches the implemented identity, namespace, check metric, and telemetry, and references existing
  local assets; unresolved required fields or identity decisions are build defects;
- both init_config/http and instances/http templates are present alongside default templates;
- each product option serves a connect, scope, or collection-cost need, declares its default and
  bounds once in spec.yaml (custom rules in validators.py), and agrees with generated configuration
  and ConfigMixin reads, with no duplicate defaults, fallbacks, or range checks in check code;
- only the designed fatal failures raise, at the failing step, and optional ones, including
  metadata, warn and continue, with no deferred raise and no custom exception the check does not
  handle differently;
- response-supplied URLs are rebuilt on, or validated against, the configured origin before
  credentials are sent;
- any connectivity or availability signal comes from a request that uses the configured credentials;
- no integration service checks were added;
- direct API logs, when required, are guarded by logs_enabled, use an integration logs stanza,
  stable streams, get_log_cursor/send_log, compound next-resume cursors where needed, bounded work,
  and contiguous commit behavior that cannot skip a failed page/file;
- reaching a log work budget preserves the next unprocessed position, including within a source
  artifact; later runs and restarts can deliver the remainder before marking the source complete.
  Truncating at the budget and warning does not satisfy resumption;
- manual persistent cache does not duplicate or outrun the send_log delivery cursor;
- command results are reported truthfully, including failures and unrun work.

Return concrete fixable inconsistencies. Missing source information or an honestly reported tool/
environment gap is not permission to invent behavior or declare success. Do not demand live API or
Docker execution in this build phase.
