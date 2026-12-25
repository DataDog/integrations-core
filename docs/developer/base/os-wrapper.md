# OS Wrapper

-----

Whenever a check reads a file, lists a directory, or runs a subprocess, use the interface the base class
provides rather than calling `open`, `os`, `shutil`, `glob`, or `subprocess` directly:

```python
with self.os.open(self.instance['log_path']) as f:
    contents = f.read()
```

Every method is a thin passthrough to the stdlib call it replaces, preceded by a validation hook. With
validation disabled, which is the default, behavior is identical to the call it replaces: the same exception
types and timing, the same permission bits on created files, the same encodings, and the same laziness.

The reason to route through it is that integrations accept paths from configuration. A file path, a
`bin_dir`, or a path to a binary the check executes can all come from a config provider that is not
trusted. The interface is the single place where those paths are checked before use, so the decision does
not have to be repeated correctly at every call site.

## Which binding to use

There are two, and choosing the wrong one will silently disable validation once it is enabled. Their names are deliberately
asymmetric so the difference is visible at the call site.

Use `self.os` for anything that touches a config-derived path. It is the binding that validation will be
attached to, so it is the only one that will ever be able to enforce anything.

The module-level `unchecked_os` singleton is permanently bound to the no-op validator and has no injection
point, so validation can never be attached to it. It exists only for code that has no check instance and
touches paths configuration cannot influence, such as loading a bundled asset shipped inside the wheel:

```python
from datadog_checks.base.utils.os_wrapper import unchecked_os

DATA = unchecked_os.open(BUNDLED_ASSET)   # reads as what it is
```

A helper that needs the interface belongs on the check, as a method, rather than importing the singleton:

```python
class MyCheck(AgentCheck):
    def get_version(self, cmd):
        return self.os.run(cmd.split(), capture_output=True, text=True)
```

The `ddev validate os-wrapper` command enforces both rules: it flags raw stdlib I/O in check code, and it flags use of
the singleton in a module that defines a check class. When a call genuinely cannot involve a config-derived
path, waive it with an inline `# SKIP_OS_WRAPPER_VALIDATION` comment explaining why. The comment can span
several lines and applies to the call directly below it.

## Available operations

| Category | Methods |
| --- | --- |
| Reading | `open`, `os_open` |
| Predicates | `exists`, `isfile`, `isdir`, `islink`, `getsize`, `access`, `stat` |
| Listing | `listdir`, `scandir`, `walk`, `glob` |
| Resolution | `realpath`, `resolve_path`, `validate_path`, `which` |
| Copying | `copy` |
| Subprocesses | `run`, `popen`, `get_subprocess_output` |

The `get_subprocess_output` method is kept separate from `run`, because it delegates to the
base helper and so preserves that helper's output decoding, empty-output handling, and logging.

### Paths handed to third-party libraries

Some libraries open a path themselves, so the read cannot be intercepted: `ssl.SSLContext`, `psutil`,
`duckdb.connect`, and the FoundationDB client all do this. For those, validate the path at the handoff, which
is the last point the check controls:

```python
context.load_verify_locations(cafile=self.os.validate_path(self.instance['ssl_cafile']))
```

Use `validate_path` rather than `resolve_path` here. Both validate, but `resolve_path` also normalizes, which
rewrites a relative path to an absolute one and therefore changes the value the library receives. That breaks
parity with passing the raw path through. Reach for `resolve_path` only when you actually want the resolved
form.

## Executables

The `run`, `popen`, and `get_subprocess_output` methods validate every program the command will actually launch, not
just the first element of the argv. Two cases matter:

- A wrapper such as `sudo` puts the real program later in the argv. `sudo {ceph_cmd}` is validated on
  `ceph_cmd`, not only on `sudo`.
- With `shell=True`, the program the OS launches is the shell. That is what gets validated, since checking
  the first word of the command string would report on a program that never runs. Prefer passing an argv
  list instead of using `shell=True`.

A bare command name such as `gunicorn` is resolved through `PATH` before being checked, because that is how
the OS resolves it.

## When validation applies

Not yet. `self.os` currently uses the no-op validator, so every method behaves exactly like the call it
replaces regardless of Agent configuration. Routing access through it now gives point-of-use validation a
single place to attach later.

How that validation is switched on is still open. Reusing `integration_ignore_untrusted_file_params` was
rejected for now: an operator who already relies on field validation would start enforcing at every migrated
call site, including fixed system paths such as `/proc` or `sudo`, with no dry run.

## Testing

The `mock_os` fixture replaces the interface at both bindings at once, so a test does not need to
know which one the check uses:

```python
def test_version(aggregator, mock_os):
    mock_os.set_command_output(['mytool', '--version'], stdout='mytool 1.2.3')
    ...
```

It also provides an in-memory filesystem through `add_file`, `add_files`, `add_dir`, and `add_symlink`, and
every method is a `MagicMock`, so `return_value`, `side_effect`, and the `assert_*` helpers all work as
usual.

The fixture is all-or-nothing: it redirects every method to the fake. A test that needs to mock a single
operation and let other I/O reach the real filesystem should patch that one method instead:

```python
with mock.patch.object(check.os, 'get_subprocess_output', return_value=(out, '', 0)):
    ...
```

## Limitations

This is a mediation layer for direct standard-library I/O. It is not a containment boundary, and the
following are explicitly out of scope:

- Paths opened inside a third-party library, beyond validating the path at the handoff as shown above.
- The shared TLS context builder. It has no check reference, so the certificate paths it probes and hands to
  `ssl` are not mediated.
- Anything a subprocess does once it has been launched.
- What a shell string executes under `shell=True`, beyond validating the shell itself.
