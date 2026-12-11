---
type: goal
name: phase4_readme_goal
---
Read the README and `assets/service_checks.json` for **${integration}**. Confirm that the
`### Service checks` section reads "See [service_checks.json][N] for a list of service checks
provided by this integration." with the actual reference number in place of `N`. Verify that
this reference is defined and links to this integration's `assets/service_checks.json`.

Fail (`valid: false`) if the sentence or its reference is missing or incorrect, or if the
section still says the integration does not include any service checks. Name the specific
correction needed. Otherwise pass (`valid: true`).
