# Test framework

-----

## Environments

Most integrations monitor services like databases or web servers, rather than system properties like CPU usage.
For such cases, you'll want to spin up an environment and gracefully tear it down when tests finish.

We define all environment actions in a [fixture](plugins.md#environment-manager) called `dd_environment` that
looks semantically like this:

```python
@pytest.fixture(scope='session')
def dd_environment():
    try:
        set_up_env()
        yield some_default_config
    finally:
        tear_down_env()
```

This is not only used for regular tests, but is also the basis of our [E2E testing](../e2e.md). The
[start](cli.md#ddev-env-start) command executes everything before the `yield` and the [stop](cli.md#ddev-env-stop)
command executes everything after it.

We provide a few utilities for common environment types.

### Docker

The `docker_run` utility makes it easy to create services using [docker-compose][docker-compose-docs].

```python
from datadog_checks.dev import docker_run

@pytest.fixture(scope='session')
def dd_environment():
    with docker_run(os.path.join(HERE, 'docker', 'compose.yaml')):
        yield ...
```

Read [the reference](#datadog_checks.dev.docker.docker_run) for more information.

### Vagrant

The Vagrant environment type allows you to test integrations using virtual machines. This is particularly useful for testing scenarios that require:

- Full operating system environments
- Specific OS configurations
- System-level integrations that cannot be containerized

#### Prerequisites

- [Vagrant](https://developer.hashicorp.com/vagrant/install) must be installed on your machine
- A virtualization provider (e.g., VirtualBox, VMware, Hyper-V)

#### Usage

To use Vagrant VMs for testing, configure your `dd_environment` fixture to return metadata specifying the `agent_type` as `vagrant`:

```python
@pytest.fixture(scope='session')
def dd_environment():
    # Set up your test environment (e.g., services, configurations)
    yield {
        'instances': [{'host': '%HOST%', 'port': 8080}]  # %HOST% will be replaced with the VM's IP
    }, {
        'agent_type': 'vagrant',
        'vagrant_box': 'generic/ubuntu2004',  # Optional: specify the Vagrant box to use
        'env': {
            'MY_ENV_VAR': 'value'  # Environment variables for the Agent
        },
        'start_commands': [  # Commands to run when starting the VM
            'sudo apt-get update',
            'sudo apt-get install -y some-package'
        ],
        'post_install_commands': [  # Commands to run after Agent installation
            'sudo systemctl start my-service'
        ]
    }
```

The Vagrant VM will be automatically provisioned with:

- The Datadog Agent installed and configured
- Your integration's configuration mounted at the appropriate location
- Any specified environment variables set
- A private network interface with IP `172.30.1.5`

You can use the `%HOST%` template variable in your configuration instead of hardcoding IP addresses. This variable will be automatically replaced with the VM's IP address (`172.30.1.5`).

Note: Vagrant environments are not supported in CI environments due to virtualization constraints.

### Kubernetes Agent

The Kubernetes Agent backend runs the Datadog Agent only in a disposable Kubernetes cluster that is owned by the E2E
fixture. The currently supported provisioner is `kind_run`, which creates the cluster before the fixture yields and deletes
the whole cluster during fixture teardown. The backend is not designed for shared or pre-existing clusters.

```python
@pytest.fixture(scope='session')
def dd_environment():
    with kind_run(conditions=[setup_workload]) as kubeconfig:
        yield {
            'instances': [
                # Use endpoints reachable from inside the cluster.
                {'openmetrics_endpoint': 'http://my-service.default.svc.cluster.local:8080/metrics'},
            ],
        }, {
            'agent_type': 'kubernetes',
            'kubernetes': {
                'kubeconfig': kubeconfig,
                # Optional: install an Autodiscovery template for this integration.
                'auto_conf': os.path.join(CHECK_ROOT, 'datadog_checks', CHECK_NAME, 'data', 'auto_conf.yaml'),
            },
        }
```

The backend uses the Agent image selected by `ddev env start --agent` or `DDEV_E2E_AGENT`, installs and synchronizes
local packages requested by `--dev` or `--base`, and implements Agent commands through `kubectl exec`. Static and
discovery E2E tests therefore continue to use `dd_agent_check` and `dd_agent_check_discovery`.

Agent images default to the `Always` pull policy so mutable release and development tags are refreshed. Environments
that import a local image into the cluster can set `image_pull_policy` to `IfNotPresent` or `Never`. The backend creates
one Agent in the fixed `ddev-agent` namespace with fixed cluster-scoped RBAC names. Resource cleanup happens when
`kind_run` deletes the whole disposable cluster.

The backend installs local packages and configuration before it runs the image's entrypoint, so the Agent starts once
under the image's default process supervisor. `ddev env reload` replaces the Agent pod and prepares the new one, which
includes reinstalling local packages and running `start_commands` and `post_install_commands` again. With the default
`Always` pull policy, the new pod also resolves the image tag again, so a reload can pick up a newer build of a mutable
tag. Select the image by digest to compare test runs against the same build.

The backend replaces the image's startup command and always runs `/bin/entrypoint.sh`. A custom Agent image that starts
through its own wrapper script skips that wrapper, so put any extra setup in the image itself or in `start_commands`.

The current implementation supports exactly one schedulable Kubernetes node.

### Terraform

The `terraform_run` utility makes it easy to create services from a directory of [Terraform][terraform-home] files.

```python
from datadog_checks.dev.terraform import terraform_run

@pytest.fixture(scope='session')
def dd_environment():
    with terraform_run(os.path.join(HERE, 'terraform')):
        yield ...
```

Currently, we only use this for services that would be too complex to setup with Docker (like OpenStack) or
things that cannot be provided by Docker (like vSphere). We provide some ready-to-use cloud
[templates][terraform-templates-location] that are available for referencing by default. We prefer using GCP when possible.

Terraform E2E tests are not run in our public CI as that would needlessly slow down builds.

Read [the reference](#datadog_checks.dev.terraform.terraform_run) for more information.

## Mocker

The `mocker` fixture is provided by the [pytest-mock][pytest-mock-github] plugin. This fixture automatically restores
anything that was mocked at the end of each test and is more ergonomic to use than stacking decorators or nesting
context managers.

Here's an example from their docs:

```python
def test_foo(mocker):
    # all valid calls
    mocker.patch('os.remove')
    mocker.patch.object(os, 'listdir', autospec=True)
    mocked_isfile = mocker.patch('os.path.isfile')
```

It also has many other nice features, like using `pytest` introspection when comparing calls.

## Benchmarks

The `benchmark` fixture is provided by the [pytest-benchmark][pytest-benchmark-github] plugin. It enables the profiling
of functions with the low-overhead [cProfile][python-cprofile] module.

It is quite useful for seeing the approximate time a given check takes to run, as well as gaining insight into any potential
performance bottlenecks. You would use it like this:

```python
def test_large_payload(benchmark, dd_run_check):
    check = AwesomeCheck('awesome', {}, [instance])

    # Run once to get any initialization out of the way.
    dd_run_check(check)

    benchmark(dd_run_check, check)
```

To add benchmarks, define a `bench` environment in `hatch.toml`:

```toml
[envs.bench]
```

By default, the [test](cli.md#ddev-test) command skips all benchmark environments. To run only benchmark
environments use the `--bench`/`-b` flag. The results are sorted by `tottime`, which is the total
time spent in the given function (and excluding time made in calls to sub-functions).

## Logs

We provide an easy way to utilize [log collection][integration-log-collection] with E2E [Docker environments](#docker).

1. Pass `mount_logs=True` to [docker_run](#datadog_checks.dev.docker.docker_run). This will use the logs example in
   the integration's [config spec](../meta/config-specs.md). For example, the following defines 2 example log files:

    ```yaml
    - template: logs
      example:
      - type: file
        path: /var/log/apache2/access.log
        source: apache
        service: apache
      - type: file
        path: /var/log/apache2/error.log
        source: apache
        service: apache
    ```

    ??? info "Alternatives"
        - If `mount_logs` is a sequence of `int`, only the selected indices (starting at 1) will be used. So,
          using the Apache example above, to only monitor the error log you would set it to `[2]`.
        - In lieu of a config spec, for whatever reason, you may set `mount_logs` to a `dict` containing the
          standard [logs][datadog-agent-logs] key.

1. All requested log files are available to reference as environment variables for any Docker calls as
   `DD_LOG_<LOG_CONFIG_INDEX>` where the indices start at 1.

     ```yaml
     volumes:
     - ${DD_LOG_1}:/usr/local/apache2/logs/access_log
     - ${DD_LOG_2}:/usr/local/apache2/logs/error_log
     ```

1. To send logs to a custom URL, set `log_url` for the configured [organization](configuration.md#organization).

## Reference

::: datadog_checks.dev.docker
    options:
      heading_level: 3
      members:
        - docker_run
        - get_docker_hostname
        - get_container_ip
        - compose_file_active

::: datadog_checks.dev.terraform
    options:
      heading_level: 3
      members:
        - terraform_run
