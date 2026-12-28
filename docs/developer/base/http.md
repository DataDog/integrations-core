# HTTP

-----

Whenever you need to make HTTP requests, the base class provides a convenience member that ensures consistent behavior
across all integrations. Its request methods and response objects follow the shape of the popular
[requests][requests-github] library, but the member is defined by its own interface rather than by that library.
Anything this page does not document is an implementation detail and may change.

The wrapper automatically parses and uses configuration from the `instance`, `init_config`, and Agent config. Also, this
is only done once during initialization and cached to reduce the overhead of every call.

For example, to make a GET request you would use:

```python
response = self.http.get(url)
```

and the wrapper will pass the right things to the underlying HTTP library. All methods accept the optional keyword
arguments listed in `HTTPRequestOptions` under [Reference](#reference), such as `stream`.

Any method-level option will override configuration. So for example if `tls_verify` was set to false and you do
`self.http.get(url, verify=True)`, then SSL certificates will be verified on that particular request. You can
use the keyword argument `persist` to override `persist_connections`.

There is also support for non-standard or legacy configurations with the `HTTP_CONFIG_REMAPPER` class attribute. For example:

```python
class MyCheck(AgentCheck):
    HTTP_CONFIG_REMAPPER = {
        'disable_ssl_validation': {
            'name': 'tls_verify',
            'default': False,
            'invert': True,
        },
        ...
    }
    ...
```

Support for Unix socket is provided via [requests-unixsocket][requests-unixsocket-pypi] and allows making UDS requests on the `unix://` scheme (not supported on Windows until Python adds support for `AF_UNIX`, see [ticket][python-bpo-af-unix-win]):

```python
url = 'unix:///var/run/docker.sock'
response = self.http.get(url)
```

## Backend-neutral mode

Set the `AGNOSTIC_HTTP_CLIENT` class attribute to opt a check into the interface this page describes:

```python
class MyCheck(AgentCheck):
    AGNOSTIC_HTTP_CLIENT = True
```

With it set, every client the check creates through `self.http` or `create_http_client()`, including the clients its
OpenMetrics and Prometheus scrapers build, returns responses that expose only the documented members and raises the
errors listed under [Errors](#errors). The `fake_http` test fixture requires it. Without it, clients return `requests`
responses and raise `requests` exceptions unchanged.

### Selecting the experimental httpx2 backend

For a check already in backend-neutral mode, set `http_backend: httpx2` in an instance to try the optional transport without
changing check code. Set it in `init_config` to select it for all instances of that check unless an instance overrides it.
Requests remains the default. Checks that have not enabled backend-neutral mode ignore this setting. An invalid selection or
a missing httpx2 installation raises a configuration error rather than falling back.

Secondary clients created through `AgentCheck.create_http_client()`, including scraper clients, inherit the backend from
that check's configuration. Passing a different `instance` or `init_config` to the method overrides request settings for
that client, but does not change its backend.

Selecting `httpx2` raises a configuration error before connecting if the Agent has `use_boringssl` enabled or if urllib3
is using its PyOpenSSL TLS adapter. The PyOpenSSL restriction applies even when `use_boringssl` is off. In either case,
keep the Requests backend by leaving `http_backend` unset or explicitly setting it to `requests`.

This is a runtime opt-in: the standard Agent dependencies include httpx2 and its dependencies even when no check selects
it. The opt-in uses httpx2 for HTTP transport and keeps Requests request preparation, authentication handlers, cookies,
and redirect handling. It does not switch all Agent traffic to httpx2 or make Requests removable.

The httpx2 backend does not support SOCKS4 or SOCKS4a. It also rejects any selected `socks5://` proxy before connecting,
regardless of the destination, without bypassing the proxy or falling back to Requests. Keep the default Requests backend
if you need Agent-side DNS. Use `socks5h://` with httpx2 only if the proxy can resolve your destinations: the proxy performs
DNS resolution in that mode, not the Agent. The httpx2 backend also rejects `tls_use_host_header` when it would override the
certificate verification name independently of SNI; keep Requests for that configuration.

Redirects can fail with httpx2 if the server sends raw non-ASCII bytes in the `Location` response header instead of a
percent-encoded URL. If you encounter this, have the server percent-encode non-ASCII URL characters or keep Requests for
that check if the redirect works there.

### Testing configuration

The `fake_http` fixture records the configuration each client is created with, but does not apply it: every client it
creates starts with defaults. Test configuration in one of these ways:

- To test how instance settings, `init_config`, and `HTTP_CONFIG_REMAPPER` aliases resolve, create the check without
  `fake_http` and assert on `check.http.options`, `check.http.tls_config`, or `check.http.get_header()`. Creating the
  client sends no request, but running the check would send real ones.
- To test configuration the check builds and passes to `create_http_client()`, such as a scraper configuration, assert
  on `fake_http.created_clients`. It holds a `RecordedClient` with the `instance`, `init_config`, and `remapper` of each
  client, in creation order.

If the check reads `options` or `tls_config` while it runs, set the values on `check.http` before running it.

### Testing TLS configuration

Each `FakeHTTPClient` starts with the real client's canonical TLS defaults. Pass `tls_config=...` to override specific
fields; overrides, including `False` and `None`, take precedence. Each client gets its own copy of the overrides, so changing
one client's TLS settings doesn't affect other clients or the caller's mapping.

Calling `fake_http.create_client()` creates a fresh client with defaults, not a copy of the parent's TLS settings.
Changing the parent fixture's `tls_config` does not configure the clients the check creates.

## Options

Some options can be set globally in `init_config` (with `instances` taking precedence).
For complete documentation of every option, see the associated configuration templates for the
[instances][config-spec-template-instances-http] and [init_config][config-spec-template-init-config-http] sections.

### Factory backend argument

The module-level `datadog_checks.base.utils.http.create_http_client()` factory accepts `backend` as a Python keyword
argument, not a YAML option. The supported values are `requests` (the default) and `httpx2`. The argument only applies
when `agnostic=True`. An unsupported backend or a missing dependency for `httpx2` raises `ConfigurationError` rather than
falling back. To select a backend in YAML with `http_backend`, see
[Selecting the experimental httpx2 backend](#selecting-the-experimental-httpx2-backend).

### Advanced TLS options

These keyword arguments are for base utilities that call the module-level
`datadog_checks.base.utils.http.create_http_client` factory. They are not instance YAML settings, and
`AgentCheck.create_http_client()` does not accept them. Pass `agnostic=True` to use the backend-neutral contract:

```python
from datadog_checks.base.utils.http import create_http_client

client = create_http_client({}, {}, agnostic=True, aia_chasing_max_depth=0)
```

The `fake_http` fixture does not patch the module-level factory. Tests for a base utility that calls it directly should
patch that utility's factory reference or exercise the real client.

- **Issuer lookup depth.** `aia_chasing_max_depth` limits how far the client follows Authority Information Access (AIA)
  issuer links after a TLS error. Set it to `0` to disable issuer lookups.
- **Origin TLS name.** `tls_server_name` overrides the origin's TLS name unless Host-header mode is in use.
- **Proxy verification.** `tls_verify_proxy` verifies HTTPS proxies separately from the origin, using system trust.
- **Client certificate errors.** `tls_client_cert_error` uses the supplied exception type for local client certificate
  or key loading failures. It does not change handshake or request errors.
- **Endpoint certificate pinning.** `tls_server_fingerprint` pins a provisioned SHA-1 leaf certificate fingerprint
  (40 hexadecimal digits) for a private endpoint. The pin replaces CA and hostname verification: the client checks the
  peer certificate on the actual
  TLS connection before sending any HTTP bytes. A mismatch fails closed without sending the request. This mode requires
  direct HTTPS and does not use proxies, redirects, connection reuse, or AIA fallback. Requests that configure a client
  certificate, private key, or separate auth-token handler are rejected. CA and hostname settings, TLS name overrides
  (including Host-header mode), and custom cipher and protocol settings do not apply to the pinned connection. Keep
  the Requests backend for this argument; `httpx2` rejects it before connecting.

## Disabling authentication

Call `self.http.disable_auth()` to suppress the client's configured `auth` (such as Basic credentials) and automatic `.netrc`
credentials on subsequent requests, including redirects:

```python
self.http.disable_auth()
response = self.http.get(url)
```

This applies to existing and newly created sessions, including requests with `auth=None`, without disabling other
environment settings, such as proxies. It does not suppress `auth_token` handling or an `Authorization` entry in `headers`.
Explicit per-request authentication still overrides client configuration.

## Reading Kubernetes resources

Use `KubernetesClient` to read resources without the Kubernetes SDK. With no `kubeconfig_path`, omitting `kubeconfig`
or passing an empty inline mapping (`{}`) uses the pod's service account. A supplied `kubeconfig_path` selects kubeconfig
validation, even if the path is an empty string. An invalid path does not fall back to the pod's service account.

Reuse one client per check. Use `with` or call `close()` when done.

```python
from datadog_checks.base.utils.kube_client import KubernetesClient

with KubernetesClient() as kube:
    pods = kube.list('pods', namespace='default', field_selector='status.phase=Running')
    lease = kube.read('leases', 'leader', group='coordination.k8s.io', namespace='default')
```

A list returns only `items` and rejects a missing or malformed array. Omit `namespace` to list across all namespaces or
list a cluster-scoped resource. A named read requires a namespace and name. Use `group` for APIs under `/apis` and
`version` for versions other than `v1`.

Invalid kubeconfig settings or local client certificates and keys raise `KubernetesConfigError`. Connection and TLS
handshake failures use the [HTTP errors](#errors) below. For a status error, check `error.response.status_code`.
Omit `timeout` to use the base HTTP default, set it to seconds to override it, or use `None` for no timeout.

### Kubeconfig credentials

Only use trusted kubeconfigs: they can run commands and read local files. The client tries legacy providers (`gcp`,
`azure`, `oidc`), then `token` or `tokenFile`, then a credential command (`exec`), then a username and password. Client
certificates work alongside these methods.

For split kubeconfigs, look for relative client certificate and key paths in the cluster file's directory, and relative
`tokenFile` paths in the user file's directory.

The client saves refreshed legacy credentials only to writable kubeconfig files, keeping permissions unchanged. It locks the
file and tries to restore it if a write fails. Outside edits or crashes can still interrupt a write.

- **GCP:** Application Default Credentials require `google-auth` in the check's Python environment. A valid token or a
  configured `cmd-path` does not.
- **OIDC:** Renewal needs `client-secret`. An empty string still uses Basic authentication. Without a secret, an unexpired
  token works but cannot renew. The client checks the issuer named in discovery and verifies its HTTPS certificate
  separately from the Kubernetes server's. If your system doesn't trust the issuer's certificate, configure
  `idp-certificate-authority` or `idp-certificate-authority-data`.

## Managing cookies

The client persists cookies that responses to persistent requests set, and sends them with later persistent requests.
Enable persistence with `persist_connections: true` in the instance or `persist=True` on each request.

With httpx2, idle connections expire after five seconds, shorter than the Agent's default 15-second check interval.
This limits connection reuse between runs but does not affect stored cookies.

Read and change the stored cookies through `self.http.cookies`:

```python
self.http.cookies.clear()
response = self.http.post(login_url, data=credentials, persist=True)
csrf_token = self.http.cookies.get('csrftoken')
```

The client follows the standard rules for which requests receive a cookie. A cookie is identified by its name, domain,
and path. When several cookies share a name, the `get` method raises `HTTPCookieConflictError` unless `domain` or `path`
selects one. Closing the client discards its cookies.

Pass `domain` when setting a credential, such as a session token or a CSRF cookie. A cookie set without a domain is
sent to every host, including the target of a redirect to another host, because the client follows redirects by
default.

## Errors

With `AGNOSTIC_HTTP_CLIENT` set, HTTP operations raise backend-neutral errors.
Import them from `datadog_checks.base.utils.http_exceptions` and catch them instead of backend-specific errors:

| Exception | Parent | Raised when |
| --- | --- | --- |
| `HTTPClientError` | `Exception` | Root of the tree. Catch this to handle any HTTP failure. |
| `HTTPClientRequestError` | `HTTPClientError` | The request never produced a usable response. |
| `HTTPClientConnectionError` | `HTTPClientRequestError` | The connection could not be established or was lost. |
| `HTTPClientSSLError` | `HTTPClientConnectionError` | The TLS handshake or certificate verification failed. |
| `HTTPClientInvalidURLError` | `HTTPClientRequestError` | The URL was rejected before a connection was attempted. |
| `HTTPClientLineTooLongError` | `HTTPClientRequestError` | A streamed body contained a line longer than the client's `max_line_size`. Also a `ValueError`. |
| `HTTPClientTimeoutError` | `HTTPClientRequestError` | The request exceeded its configured timeout. |
| `HTTPClientConnectTimeoutError` | `HTTPClientTimeoutError` | The timeout elapsed while establishing the connection. |
| `HTTPClientReadTimeoutError` | `HTTPClientTimeoutError` | The timeout elapsed while waiting for response data. |
| `HTTPClientStatusError` | `HTTPClientError` | An error status was raised through `raise_for_status()`. |
| `HTTPClientPeerCertUnavailableError` | `HTTPClientError` | `get_peer_cert(raise_if_unavailable=True)` was called on a response whose connection exposes no certificate lookup. Errors from the lookup itself propagate unchanged. |

Unlike in `requests`, a timeout is never a connection error. Catch `HTTPClientRequestError` to handle both.

Errors translated from a `requests` exception also subclass the `requests` exception they replace, and therefore
`OSError`, so that handlers in checks that have not opted in keep matching. `HTTPClientLineTooLongError` has no
`requests` counterpart and subclasses `ValueError` instead. Opted-in checks must not rely on those bases.

For example, a check that skips optional data when its endpoint is unavailable looks like this:

```python
from datadog_checks.base.utils.http_exceptions import HTTPClientError

try:
    response = self.http.get(url)
    response.raise_for_status()
except HTTPClientError as e:
    self.log.debug('Could not retrieve version metadata: %s', e)
    return
```

A few failures fall outside this tree, so handle them separately from the types listed here:

- Calling `response.json()` on a body that is not valid JSON raises the standard library's `json.JSONDecodeError`, a
  subclass of `ValueError`.
- Errors that an `auth_token` reader or writer raises, other than HTTP failures, propagate unchanged.
- Calling `cookies.get` when more than one persisted cookie matches raises `HTTPCookieConflictError`, a subclass of
  `RuntimeError`. The lookup is ambiguous; the endpoint did not fail.

## Reference

Opted-in checks may use the members documented below. To annotate clients and responses, import `HTTPClient`
and `HTTPResponse` from `datadog_checks.base.utils.http_protocol`.

::: datadog_checks.base.utils.http_protocol.HTTPClient
    options:
      heading_level: 3

::: datadog_checks.base.utils.http_protocol.HTTPCookies
    options:
      heading_level: 3

::: datadog_checks.base.utils.http_protocol.HTTPRequestOptions
    options:
      heading_level: 3

::: datadog_checks.base.utils.http_protocol.HTTPResponse
    options:
      heading_level: 3

::: datadog_checks.base.utils.http_protocol.HTTPHeaders
    options:
      heading_level: 3
      members: false

## Future

- Support for configuring cookies! Since they can be set globally, per-domain, and even per-path, the configuration may be complex
  if not thought out adequately. We'll discuss options for what that might look like. Only our `spark` and `cisco_aci` checks
  currently set cookies, and that is based on code logic, not configuration.
