# Crossplane kind lab

The lab is built by `setup_crossplane` in `tests/conftest.py`, which is the source of truth for the steps. It installs
the Crossplane Helm chart (the `crossplane_version` value in the Hatch matrix, exported as `CROSSPLANE_VERSION`) with
`metrics.enabled=true`, then applies the manifests in this directory.

## Endpoints

| Endpoint | Service | Ready once it serves |
| --- | --- | --- |
| core | `crossplane-metrics:8080` | `function_run_function_request_total` |
| provider | `provider-nop-metrics:8080` | `crossplane_managed_resource_exists` |
| upjet | `provider-aws-s3-metrics:8080` | `upjet_resource_external_api_calls_total` |

All serve `/metrics` over plain HTTP without auth.
