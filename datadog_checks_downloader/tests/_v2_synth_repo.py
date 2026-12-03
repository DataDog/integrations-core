# (C) Datadog, Inc. 2024-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

"""Synthetic TUF repository builder for v2 downloader tests."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler
from pathlib import Path
from socketserver import BaseRequestHandler, TCPServer

from securesystemslib.signer import CryptoSigner, Key
from tuf.api.metadata import (
    DelegatedRole,
    Delegations,
    Metadata,
    MetaFile,
    Role,
    Root,
    Snapshot,
    TargetFile,
    Targets,
    Timestamp,
)

SPEC_VERSION = '1.0.31'
EXPIRY = datetime(2099, 1, 1, tzinfo=timezone.utc)
TOP_LEVEL_ROLES = ('root', 'targets', 'snapshot', 'timestamp')


def _make_signers(role_names: tuple[str, ...]) -> tuple[dict[str, CryptoSigner], dict[str, Key]]:
    signers: dict[str, CryptoSigner] = {}
    public_keys: dict[str, Key] = {}
    for role in role_names:
        signer = CryptoSigner.generate_ed25519()
        signers[role] = signer
        public_keys[role] = signer.public_key
    return signers, public_keys


def _write_target_blob(targets_dir: Path, target_path: str, blob: bytes, hash_hex: str) -> None:
    dirname, _, basename = target_path.rpartition('/')
    hashed_basename = f'{hash_hex}.{basename}'
    on_disk_path = targets_dir / dirname / hashed_basename
    on_disk_path.parent.mkdir(parents=True, exist_ok=True)
    on_disk_path.write_bytes(blob)


def build_delegated_repo(
    root_dir: Path,
    delegated_targets: dict[str, bytes],
    delegated_role_name: str = 'pointers',
    paths: list[str] | None = None,
    path_hash_prefixes: list[str] | None = None,
) -> None:
    """Materialize a signed v2-style TUF repo with one delegated targets role."""
    if (paths is None) == (path_hash_prefixes is None):
        raise ValueError('exactly one of paths or path_hash_prefixes must be set')

    metadata_dir = root_dir / 'metadata'
    targets_dir = root_dir / 'targets'
    metadata_dir.mkdir(parents=True, exist_ok=True)
    targets_dir.mkdir(parents=True, exist_ok=True)

    signers, public_keys = _make_signers(TOP_LEVEL_ROLES + (delegated_role_name,))

    target_files: dict[str, TargetFile] = {}
    for target_path, blob in delegated_targets.items():
        tf = TargetFile.from_data(target_path, blob, hash_algorithms=['sha256'])
        target_files[target_path] = tf
        _write_target_blob(targets_dir, target_path, blob, next(iter(tf.hashes.values())))

    delegated_targets_md = Metadata(
        signed=Targets(version=1, spec_version=SPEC_VERSION, expires=EXPIRY, targets=target_files),
    )
    delegated_targets_md.sign(signers[delegated_role_name])
    delegated_targets_md.to_file(str(metadata_dir / f'1.{delegated_role_name}.json'))

    delegated_role = DelegatedRole(
        name=delegated_role_name,
        keyids=[public_keys[delegated_role_name].keyid],
        threshold=1,
        terminating=False,
        paths=paths,
        path_hash_prefixes=path_hash_prefixes,
    )
    delegations = Delegations(
        keys={public_keys[delegated_role_name].keyid: public_keys[delegated_role_name]},
        roles={delegated_role_name: delegated_role},
    )

    top_targets_md = Metadata(
        signed=Targets(version=1, spec_version=SPEC_VERSION, expires=EXPIRY, delegations=delegations),
    )
    top_targets_md.sign(signers['targets'])
    top_targets_md.to_file(str(metadata_dir / '1.targets.json'))

    snapshot_md = Metadata(
        signed=Snapshot(
            version=1,
            spec_version=SPEC_VERSION,
            expires=EXPIRY,
            meta={
                'targets.json': MetaFile(version=1),
                f'{delegated_role_name}.json': MetaFile(version=1),
            },
        ),
    )
    snapshot_md.sign(signers['snapshot'])
    snapshot_md.to_file(str(metadata_dir / '1.snapshot.json'))

    timestamp_md = Metadata(
        signed=Timestamp(version=1, spec_version=SPEC_VERSION, expires=EXPIRY, snapshot_meta=MetaFile(version=1)),
    )
    timestamp_md.sign(signers['timestamp'])
    timestamp_md.to_file(str(metadata_dir / 'timestamp.json'))

    roles = {name: Role(keyids=[public_keys[name].keyid], threshold=1) for name in TOP_LEVEL_ROLES}
    root_keys = {public_keys[name].keyid: public_keys[name] for name in TOP_LEVEL_ROLES}
    root_md = Metadata(
        signed=Root(
            version=1,
            spec_version=SPEC_VERSION,
            expires=EXPIRY,
            keys=root_keys,
            roles=roles,
            consistent_snapshot=True,
        ),
    )
    root_md.sign(signers['root'])
    root_md.to_file(str(metadata_dir / '1.root.json'))
    root_md.to_file(str(metadata_dir / 'root.json'))


class _ReuseTCPServer(TCPServer):
    allow_reuse_address = True


def _serve(handler: Callable[..., BaseRequestHandler]) -> Iterator[str]:
    with _ReuseTCPServer(('127.0.0.1', 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{port}'
        finally:
            httpd.shutdown()
            thread.join(timeout=2)


@contextmanager
def serve_directory(directory: Path) -> Iterator[str]:
    """Serve ``directory`` over HTTP for the duration of the context."""
    yield from _serve(partial(SimpleHTTPRequestHandler, directory=str(directory)))


@contextmanager
def serve_flaky_directory(directory: Path, fail_path: str, fail_count: int, fail_status: int) -> Iterator[str]:
    """Like ``serve_directory``, but respond *fail_status* to the first *fail_count* requests for *fail_path*."""
    remaining = [fail_count]

    class _FlakyHandler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path == fail_path and remaining[0] > 0:
                remaining[0] -= 1
                self.send_response(fail_status)
                self.end_headers()
                return
            super().do_GET()

    yield from _serve(partial(_FlakyHandler, directory=str(directory)))


@contextmanager
def serve_proxy(body: bytes) -> Iterator[tuple[str, list[str]]]:
    """Act as a forward HTTP proxy that answers every GET with *body*; yield its URL and the URLs it was asked for."""
    requested_urls: list[str] = []

    class _ProxyHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            # A client talking to a forward proxy sends the absolute URL as the request target.
            requested_urls.append(self.path)
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with contextmanager(_serve)(_ProxyHandler) as url:
        yield url, requested_urls


@contextmanager
def serve_truncated_body(body: bytes) -> Iterator[str]:
    """Answer every GET by announcing more bytes than *body* and closing the connection after sending it."""

    class _TruncatingHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Length', str(len(body) + 1))
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

    yield from _serve(_TruncatingHandler)
