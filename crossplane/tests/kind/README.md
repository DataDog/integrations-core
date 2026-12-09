# Crossplane kind lab

## Helm chart

- Repository: `https://charts.crossplane.io/stable`
- Chart: `crossplane`
- Version: `2.5.0` (the `crossplane_version` value in the Hatch matrix, exported as `CROSSPLANE_VERSION`)
- Release name: `crossplane`
- Namespace: `crossplane-system` (created by the install)
- Values: `metrics.enabled=true`. The chart exposes no metrics port without it.

Install it with `helm upgrade --install crossplane crossplane --repo https://charts.crossplane.io/stable
--version 2.5.0 --namespace crossplane-system --create-namespace --set metrics.enabled=true --wait`, then wait for the
`crossplane` and `crossplane-rbac-manager` deployments to roll out.

## Manifests, in order

1. `packages.yaml`, `provider-aws.yaml`, `localstack.yaml`. Then wait for `provider.pkg.crossplane.io/provider-nop`,
   `provider.pkg.crossplane.io/provider-aws-s3` and `function.pkg.crossplane.io/function-patch-and-transform` to be
   `Healthy`.
2. `metrics-services.yaml`. The chart and the package manager create no Services for the metrics port, so this adds
   `crossplane-metrics`, `provider-nop-metrics` and `provider-aws-s3-metrics` in `crossplane-system`, all on port 8080.
3. `xrd.yaml`. Wait for `compositeresourcedefinition.apiextensions.crossplane.io/xnopapps.example.crossplane.io` to be
   `Established`.
4. `xr.yaml`. Wait for all `xnopapps` in `default` to be `Ready`.
5. Wait for `deployment/localstack` in `localstack` to roll out, then apply `aws-providerconfig.yaml` and `bucket.yaml`
   (retry until the CRDs exist). Wait for `bucket.s3.aws.upbound.io/crossplane-e2e-valid` to be `Ready`.

## Endpoints

| Endpoint | Service | Ready once it serves |
| --- | --- | --- |
| core | `crossplane-metrics:8080` | `function_run_function_request_total` |
| provider | `provider-nop-metrics:8080` | `crossplane_managed_resource_exists` |
| upjet | `provider-aws-s3-metrics:8080` | `upjet_resource_external_api_calls_total` |

All serve `/metrics` over plain HTTP without auth.
