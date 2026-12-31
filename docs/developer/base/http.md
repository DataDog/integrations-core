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

The Requests backend supports `unix://` URLs for Unix domain sockets via [requests-unixsocket][requests-unixsocket-pypi] (not supported on Windows until Python adds support for `AF_UNIX`, see [ticket][python-bpo-af-unix-win]):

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

For a check already in backend-neutral mode, set `http_backend: httpx2` in an instance to try the native backend without
changing check code. Set it in `init_config` to select it for all instances unless an instance overrides it. Requests
remains the default, including when explicitly selected with `http_backend: requests`. Legacy checks ignore the setting.
An invalid selection or a missing httpx2 dependency raises `ConfigurationError` rather than falling back.

Secondary clients created through `AgentCheck.create_http_client()`, including scraper clients, inherit the check's
backend. Passing a different `instance` or `init_config` overrides that client's request settings, not its backend.

The experimental backend uses `httpx2.Client` for requests, redirects, cookies, and connection pooling. It does not
create a Requests session or consult `.netrc`, even when `trust_env` is enabled. This is a runtime opt-in: the standard
Agent dependencies include httpx2 even when no check selects it, and other Agent HTTP traffic does not switch backends.

Use Requests if the check needs any of the following:

- Unix domain sockets, `auth_token` readers or retries (including OAuth and DC/OS), or authentication other than Basic
  or Digest. Requests auth handlers and callables are not supported by httpx2.
- Alternate TLS identity (`tls_server_name` or `tls_use_host_header`), custom `tls_protocols_allowed`, certificate
  pinning, or AIA issuer recovery. The backend does not attempt AIA recovery, even with the default depth; a nondefault
  positive depth is rejected.
- BoringSSL or active urllib3 PyOpenSSL injection. The latter blocks httpx2 even when `use_boringssl` is off.

The native backend does not reproduce Requests-specific URL normalization, such as trimming leading whitespace, or
replay a consumed upload stream when a redirect requires the body again. Redirect handling, response encoding, and
connection reuse can differ between libraries.
`response.elapsed` includes redirect hops and intermediate body reads, not just the final hop.

#### Limited runtime fallback

The experimental backend can make one Requests attempt if its native transport confirms a TCP connection refusal
before sending HTTP bytes. This applies only to a direct, bodyless plaintext `GET` or `HEAD` that does not use
redirects, authentication, cookies, streaming or connection persistence. Requests uses the same request target,
ignores environment proxies and credentials, and caps each connect and read timeout at one second. The next logical
request starts on httpx2 again.

This is not general failover: HTTPS, proxied requests, unsupported settings, HTTP status responses and errors that do
not prove whether the request was sent do not qualify. Requests remains the default backend.

#### Native proxy policy

With Requests, a per-request `proxies` map can still use trusted environment proxies for schemes it does not name.
For example, passing an explicit `http` route can leave HTTPS requests using `HTTPS_PROXY`. With httpx2, a nonempty
explicit map disables environment proxy discovery. In the same example, HTTPS goes direct unless another explicit
route matches.

- Without an explicit proxy mapping, httpx2 uses its own environment proxy discovery when `trust_env=True` (the
  default). Environment proxy schemes, proxy TLS defaults, and `NO_PROXY` matching on each redirect hop follow
  httpx2's rules. A persistent client reads the environment when it is created. Setting `trust_env=False` disables
  environment discovery, not explicitly configured routes.
- Explicit instance, `init_config`, or Agent proxy settings, supplemented or overridden by per-request `proxies`,
  are separate from the environment. They do not fill in missing schemes from the environment, and environment
  `NO_PROXY` does not override them. Mapping keys are `http`, `https`, `all`, or exact hosts in `scheme://host` form.
  Use `http://`, `https://`, or `socks5h://` proxy URLs. SOCKS5h resolves destination hostnames on the proxy; the native
  backend rejects explicit `socks4://`, `socks4a://`, and `socks5://` URLs before sending. Put credentials in the proxy
  URL, not in a `Proxy-Authorization` request header.
- `skip_proxy` disables default proxy routing; explicit per-request `proxies` can still select a proxy. Configured
  `no_proxy` rules use the Agent's matching rules unless `proxies` is supplied per request. A redirect across an
  Agent-configured proxy bypass boundary fails before the next hop. This restriction does not apply to native
  environment `NO_PROXY` matching.
- To use `tls_verify_proxy` with httpx2, configure the HTTPS proxy explicitly rather than relying on environment
  discovery. It verifies the proxy with system trust independently of origin verification.

### HTTP telemetry

HTTP telemetry helps troubleshoot check HTTP requests, including during the experimental httpx2 rollout. On an Agent
with the HTTP telemetry sink, set `http_telemetry: true` in `init_config` to enroll a check's instances. An instance can
opt in or override the default with `http_telemetry: true` or `false`. The setting is off by default and applies to both
legacy Requests and backend-neutral clients built by `AgentCheck.create_http_client()`, including `self.http`. It does
not change backend selection or enable fallback. Clients built outside that factory are not enrolled automatically.
An Agent without the sink ignores the flag.

The sink receives counter increments for each client attempt (`requests`, `httpx2`, `requests_fallback`), for each
finished logical request (only its final path), and for accepted or rejected native client initialization. A recovered
request records the native failure and the Requests fallback outcome, plus one logical outcome. Redirects and auth
exchanges within a backend attempt do not increment it again. The outcome is an HTTP status class or a bounded failure
category. A final body failure or a stream closed before completion is distinct from a successful HTTP response; an
unconsumed stream discarded without closing is recorded when it is collected. A successful HTTP response alone does
not prove the check collected successfully.

The sink does not receive URLs, endpoint identifiers, headers, credentials, bodies, raw exceptions or instance IDs.
Integration names are bounded by the Agent, with unrecognized checks grouped under `other`. Enrollment alone does not
export data: export requires Agent Telemetry collection, a matching telemetry profile and an intake allowlist.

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

The module-level `datadog_checks.base.utils.http.create_http_client()` factory accepts the Python keyword `backend`
when `agnostic=True`. Supported values are `requests` (the default) and `httpx2`. To select a backend in YAML, use
[`http_backend`](#selecting-the-experimental-httpx2-backend) instead.

### TLS issuer recovery

The `aia_chasing_max_depth` argument limits how far a client follows Authority Information Access (AIA) issuer links after
a TLS error. Omit it to keep the default depth. Use `self.create_http_client(aia_chasing_max_depth=0)` to return TLS errors
without a separate connection to look for missing issuer certificates or a recovery retry. It does not disable TLS
verification or change which certificates the client uses. This is a per-client argument, not an instance YAML setting.
The `fake_http` fixture records explicit values in `created_clients` and records `None` if the check leaves the depth at
its default. The native backend never looks up issuers and accepts only `0` or the factory default.

### Advanced TLS options

Base utilities that construct their own clients can use `aia_chasing_max_depth` on the module-level factory too.
Pass `agnostic=True` to use the backend-neutral contract:

```python
from datadog_checks.base.utils.http import create_http_client

client = create_http_client({}, {}, agnostic=True, aia_chasing_max_depth=0)
```

The `fake_http` fixture does not patch the module-level factory. Tests for a base utility that calls it directly should
patch that utility's factory reference or exercise the real client.

The following additional keyword arguments are only for base utilities that call the module-level factory. They are not
instance YAML settings, and `AgentCheck.create_http_client()` does not accept them.

- **Origin TLS name.** `tls_server_name` overrides the origin's TLS name unless Host-header mode is in use. Requests only.
- **Proxy verification.** `tls_verify_proxy` verifies HTTPS proxies separately from the origin, using system trust.
  The native backend requires [explicit proxy configuration](#native-proxy-policy) instead of environment discovery.
- **Client certificate errors.** `tls_client_cert_error` uses the supplied exception type for local client certificate
  or key loading failures. It does not change handshake or request errors.
- **Endpoint certificate pinning.** `tls_server_fingerprint` pins a provisioned SHA-1 leaf certificate fingerprint
  (40 hexadecimal digits) for a private endpoint. The pin replaces CA and hostname verification: the client checks the
  peer certificate on the actual
  TLS connection before sending any HTTP bytes. A mismatch fails closed without sending the request. This mode requires
  direct HTTPS and does not use proxies, redirects, connection reuse, or AIA fallback. Requests that configure a client
  certificate, private key, or separate auth-token handler are rejected. CA and hostname settings, TLS name overrides
  (including Host-header mode), and custom cipher and protocol settings do not apply to the pinned connection.
  Pinning is supported only on Requests.

## Disabling authentication

Call `self.http.disable_auth()` to suppress the client's configured `auth` (such as Basic credentials) on subsequent
requests, including redirects. It also suppresses automatic `.netrc` credentials on Requests; httpx2 never uses `.netrc`.

```python
self.http.disable_auth()
response = self.http.get(url)
```

This applies to existing and newly created sessions, including requests with `auth=None`, without disabling other
environment settings, such as proxies. It does not suppress an `Authorization` entry in `headers` or, on Requests,
`auth_token` handling. Explicit per-request authentication still overrides client configuration.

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
Enable persistence with `persist_connections: true` in the instance or `persist=True` on each request. With httpx2,
connection pools are separated by TLS and proxy settings, and idle connections use the library's default expiry
(currently five seconds). This does not affect stored cookies. Read and change them through `self.http.cookies`:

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
