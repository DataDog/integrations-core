# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Checkout containment, target fingerprinting, and exclusive checkout ownership."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import sys
import threading
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path

from ddev.ai.config.models import ResolvedFlow
from ddev.cli.meta.ai.runs import RunTargetState, ai_runs_dir, flow_slug

if sys.platform == "win32":  # pragma: no cover - Windows
    import msvcrt
else:
    import fcntl


CHECKOUT_LOCK_FILENAME = ".checkout.lock"

_active_checkouts: set[Path] = set()
_active_checkouts_guard = threading.Lock()


class LaunchRefusalReason(StrEnum):
    """Machine-readable reason why a flow launch was refused."""

    RUN_EXISTS = "run_exists"
    CHECKOUT_BUSY = "checkout_busy"
    UNSAFE_TARGET = "unsafe_target"
    STALE_REPLACEMENT = "stale_replacement"
    NOT_RESUMABLE = "not_resumable"


class LaunchRefusedError(Exception):
    """Raised at the shared launch boundary when a launch is not permitted."""

    def __init__(
        self,
        reason: LaunchRefusalReason,
        message: str,
        *,
        run_dir: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.run_dir = run_dir


def validate_checkout_paths(repo_root: str | Path) -> tuple[Path, Path, Path]:
    """Validate checkout root, `.ddev`, run root, and lock path without mutating the filesystem."""
    supplied_root = Path(repo_root)
    try:
        if not supplied_root.is_dir():
            raise LaunchRefusedError(
                LaunchRefusalReason.UNSAFE_TARGET,
                f"Refusing to launch in missing or non-directory checkout: {repo_root}",
            )
        write_root = supplied_root.resolve(strict=True)
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to launch in missing or invalid checkout: {repo_root}",
        ) from error

    ddev_dir = write_root / ".ddev"
    if ddev_dir.is_symlink():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use symlinked .ddev directory: {ddev_dir}",
        )
    if ddev_dir.exists() and not ddev_dir.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use non-directory .ddev path: {ddev_dir}",
        )
    if not ddev_dir.resolve().is_relative_to(write_root):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use .ddev directory outside repository: {ddev_dir}",
        )

    run_root = ai_runs_dir(write_root)
    if run_root.is_symlink():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use AI run directory outside repository: {run_root}",
        )
    if run_root.exists() and not run_root.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use non-directory AI run root: {run_root}",
        )
    run_parent = run_root.resolve()
    if not run_parent.is_relative_to(write_root):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use AI run directory outside repository: {run_root}",
        )

    lock_path = run_root / CHECKOUT_LOCK_FILENAME
    if lock_path.is_symlink() or (lock_path.exists() and lock_path.is_dir()):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use unsafe checkout lock path: {lock_path}",
        )

    return write_root, run_root, run_parent


def validate_target_paths(repo_root: str | Path, flow: ResolvedFlow) -> tuple[Path, Path, Path]:
    """Validate checkout and flow run-directory containment without creating directories."""
    write_root, run_root, run_parent = validate_checkout_paths(repo_root)
    run_dir = run_root / flow_slug(flow)
    if run_dir.is_symlink():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use symlinked run directory: {run_dir}",
            run_dir=run_dir,
        )
    if run_dir.resolve() != run_parent / run_dir.name:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use redirected run directory: {run_dir}",
            run_dir=run_dir,
        )
    if run_dir.exists() and not run_dir.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use non-directory run target: {run_dir}",
            run_dir=run_dir,
        )
    return write_root, run_parent, run_dir


def _hash_directory_tree(root: Path, current: Path, digest: hashlib._Hash) -> None:
    entries = sorted(os.scandir(current), key=lambda entry: entry.name)
    for entry in entries:
        entry_path = Path(entry.path)
        rel = entry_path.relative_to(root).as_posix()
        if entry.is_symlink():
            digest.update(f"symlink:{rel}:{os.readlink(entry_path)}\n".encode())
        elif entry.is_dir(follow_symlinks=False):
            digest.update(f"dir:{rel}\n".encode())
            _hash_directory_tree(root, entry_path, digest)
        elif entry.is_file(follow_symlinks=False):
            with entry_path.open("rb") as handle:
                file_digest = hashlib.file_digest(handle, "sha256").hexdigest()
            digest.update(f"file:{rel}:{file_digest}\n".encode())
        else:
            digest.update(f"other:{rel}\n".encode())


def fingerprint_run_dir(run_dir: Path, state: RunTargetState) -> str:
    """Return a deterministic content digest of `run_dir` for replacement verification."""
    if state is RunTargetState.ABSENT:
        return "absent"
    if state is RunTargetState.EMPTY:
        return "empty"
    digest = hashlib.sha256()
    digest.update(f"state:{state.value}\n".encode())
    try:
        _hash_directory_tree(run_dir, run_dir, digest)
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error
    return digest.hexdigest()


def _acquire_os_lock(fd: int, write_root: Path) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise LaunchRefusedError(
                LaunchRefusalReason.CHECKOUT_BUSY,
                f"Another Togo run is already active in checkout: {write_root}",
            ) from error
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if isinstance(error, BlockingIOError) or error.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise LaunchRefusedError(
                    LaunchRefusalReason.CHECKOUT_BUSY,
                    f"Another Togo run is already active in checkout: {write_root}",
                ) from error
            raise


def _release_os_lock(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


@contextlib.contextmanager
def checkout_lock(repo_root: str | Path) -> Iterator[None]:
    """Hold non-blocking exclusive ownership of a checkout in-process and across OS processes.

    Keeps the lock file on disk after release to avoid Unix unlink races.
    """
    write_root, run_root, _run_parent = validate_checkout_paths(repo_root)

    with _active_checkouts_guard:
        if write_root in _active_checkouts:
            raise LaunchRefusedError(
                LaunchRefusalReason.CHECKOUT_BUSY,
                f"Another Togo run is already active in checkout: {write_root}",
            )
        _active_checkouts.add(write_root)

    fd: int | None = None
    locked = False
    try:
        run_root.mkdir(parents=True, exist_ok=True)
        validate_checkout_paths(write_root)
        lock_path = run_root / CHECKOUT_LOCK_FILENAME
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(lock_path, flags, 0o600)
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.EISDIR):
                raise LaunchRefusedError(
                    LaunchRefusalReason.UNSAFE_TARGET,
                    f"Refusing to use unsafe checkout lock path: {lock_path}",
                ) from error
            raise

        _acquire_os_lock(fd, write_root)
        locked = True
        yield
    finally:
        if fd is not None:
            if locked:
                _release_os_lock(fd)
            with contextlib.suppress(OSError):
                os.close(fd)
        with _active_checkouts_guard:
            _active_checkouts.discard(write_root)
