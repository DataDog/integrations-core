# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Checkout containment, target fingerprinting, and exclusive checkout ownership."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import os
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from enum import StrEnum
from pathlib import Path

from ddev.ai.config.models import ResolvedFlow
from ddev.cli.meta.ai.runs import RunTargetState, ai_runs_dir, flow_slug

if sys.platform == "win32":  # pragma: no cover - Windows
    import msvcrt
else:
    import fcntl


CHECKOUT_LOCK_FILENAME = "togo.lock"
SCAN_CHUNK_SIZE = 65536

_active_checkouts: set[Path] = set()
_active_checkouts_guard = threading.Lock()


type EntryMetadata = tuple[str, int, int, int, int, int, str | None]


class ScanCancelledError(Exception):
    """Internal signal raised when a cooperative off-loop scan is cancelled."""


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


def checkout_lock_path(write_root: Path) -> Path:
    """Return the checkout-local lock path outside `.ddev/togo-executions/`."""
    return write_root / ".ddev" / CHECKOUT_LOCK_FILENAME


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
    run_root = ai_runs_dir(write_root)
    try:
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

        if sys.platform == "win32":
            lock_path = checkout_lock_path(write_root)
            if lock_path.is_symlink() or (lock_path.exists() and lock_path.is_dir()):
                raise LaunchRefusedError(
                    LaunchRefusalReason.UNSAFE_TARGET,
                    f"Refusing to use unsafe checkout lock path: {lock_path}",
                )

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
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect checkout paths under {write_root}: {error}",
        ) from error

    return write_root, run_root, run_parent


def validate_target_paths(repo_root: str | Path, flow: ResolvedFlow) -> tuple[Path, Path, Path]:
    """Validate checkout and flow run-directory containment without creating directories."""
    write_root, run_root, run_parent = validate_checkout_paths(repo_root)
    run_dir = run_root / flow_slug(flow)
    try:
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
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error
    return write_root, run_parent, run_dir


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ScanCancelledError("Run target scan cancelled")


def _entry_metadata(path: Path) -> EntryMetadata:
    st = os.lstat(path)
    mode = st.st_mode
    if stat.S_ISLNK(mode):
        kind = "symlink"
        target: str | None = os.readlink(path)
    elif stat.S_ISDIR(mode):
        kind = "dir"
        target = None
    elif stat.S_ISREG(mode):
        kind = "file"
        target = None
    else:
        kind = "other"
        target = None
    return (kind, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, target)


def _hash_file_chunks(path: Path, cancel_event: threading.Event | None) -> str:
    file_digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            _check_cancelled(cancel_event)
            chunk = handle.read(SCAN_CHUNK_SIZE)
            if not chunk:
                break
            file_digest.update(chunk)
    return file_digest.hexdigest()


def _walk_run_tree(
    root: Path,
    current: Path,
    metadata: dict[str, EntryMetadata],
    cancel_event: threading.Event | None,
    *,
    digest: hashlib._Hash | None = None,
) -> None:
    _check_cancelled(cancel_event)
    with os.scandir(current) as it:
        entries = sorted(it, key=lambda entry: entry.name)
    for entry in entries:
        _check_cancelled(cancel_event)
        entry_path = Path(entry.path)
        rel = entry_path.relative_to(root).as_posix()
        meta = _entry_metadata(entry_path)
        metadata[rel] = meta
        kind, _dev, _ino, _size, _mtime, _ctime, symlink_target = meta
        if kind == "dir":
            if digest is not None:
                digest.update(f"dir:{rel}\n".encode())
            _walk_run_tree(root, entry_path, metadata, cancel_event, digest=digest)
        elif digest is not None:
            if kind == "symlink":
                digest.update(f"symlink:{rel}:{symlink_target}\n".encode())
            elif kind == "file":
                file_hex = _hash_file_chunks(entry_path, cancel_event)
                digest.update(f"file:{rel}:{file_hex}\n".encode())
            else:
                digest.update(f"other:{rel}\n".encode())


def fingerprint_run_dir(
    run_dir: Path,
    state: RunTargetState,
    *,
    cancel_event: threading.Event | None = None,
) -> str:
    """Return a deterministic content digest of `run_dir`, verifying metadata stability after hashing."""
    _check_cancelled(cancel_event)
    if state is RunTargetState.ABSENT:
        return "absent"
    if state is RunTargetState.EMPTY:
        return "empty"
    digest = hashlib.sha256()
    digest.update(f"state:{state.value}\n".encode())
    before_meta: dict[str, EntryMetadata] = {}
    after_meta: dict[str, EntryMetadata] = {}
    try:
        before_meta["."] = _entry_metadata(run_dir)
        _walk_run_tree(run_dir, run_dir, before_meta, cancel_event, digest=digest)
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error

    try:
        after_meta["."] = _entry_metadata(run_dir)
        _walk_run_tree(run_dir, run_dir, after_meta, cancel_event)
    except FileNotFoundError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.STALE_REPLACEMENT,
            f"Refusing to replace run directory {run_dir}: target changed during verification.",
            run_dir=run_dir,
        ) from error
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error

    if after_meta != before_meta:
        raise LaunchRefusedError(
            LaunchRefusalReason.STALE_REPLACEMENT,
            f"Refusing to replace run directory {run_dir}: target changed during verification.",
            run_dir=run_dir,
        )
    return digest.hexdigest()


async def run_cancellable_scan[T](fn: Callable[[threading.Event], T]) -> T:
    """Run a blocking scan off the event loop, stopping and draining it before propagating cancellation."""
    cancel_event = threading.Event()
    scan_task = asyncio.create_task(asyncio.to_thread(fn, cancel_event))
    cancelled_error: asyncio.CancelledError | None = None
    while not scan_task.done():
        try:
            await asyncio.shield(scan_task)
        except asyncio.CancelledError as error:
            if scan_task.cancelled():
                raise
            cancelled_error = error
            cancel_event.set()
            if scan_task.done():
                break
        except Exception:
            if cancelled_error is None:
                raise
            break
    if cancelled_error is not None:
        late_error: Exception | None = None
        try:
            await scan_task
        except ScanCancelledError:
            pass
        except Exception as error:
            late_error = error
        if late_error is not None:
            raise cancelled_error from late_error
        raise cancelled_error
    return await scan_task


def _acquire_os_lock(fd: int, write_root: Path) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError as error:
            raise LaunchRefusedError(
                LaunchRefusalReason.UNSAFE_TARGET,
                f"Cannot acquire checkout lock for {write_root}: {error}",
            ) from error
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if isinstance(error, BlockingIOError) or error.errno in (
                errno.EACCES,
                errno.EAGAIN,
                errno.EDEADLK,
                errno.EWOULDBLOCK,
            ):
                raise LaunchRefusedError(
                    LaunchRefusalReason.CHECKOUT_BUSY,
                    f"Another Togo run is already active in checkout: {write_root}",
                ) from error
            raise LaunchRefusedError(
                LaunchRefusalReason.UNSAFE_TARGET,
                f"Cannot acquire checkout lock for {write_root}: {error}",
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
            raise LaunchRefusedError(
                LaunchRefusalReason.UNSAFE_TARGET,
                f"Cannot acquire checkout lock for {write_root}: {error}",
            ) from error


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

    On Unix, locks a read-only descriptor of the canonical checkout directory itself so removing
    ignored files cannot unlink the lock inode. On Windows, uses `<write_root>/.ddev/togo.lock`
    and keeps the file on disk after release.
    """
    write_root, _run_root, _run_parent = validate_checkout_paths(repo_root)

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
        if sys.platform == "win32":  # pragma: no cover - Windows
            lock_target = checkout_lock_path(write_root)
            try:
                ddev_dir = write_root / ".ddev"
                ddev_dir.mkdir(parents=True, exist_ok=True)
                validate_checkout_paths(write_root)
                flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(lock_target, flags, 0o600)
            except OSError as error:
                raise LaunchRefusedError(
                    LaunchRefusalReason.UNSAFE_TARGET,
                    f"Refusing to use unsafe checkout lock path: {lock_target}: {error}",
                ) from error
        else:
            try:
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(write_root, flags)
            except OSError as error:
                raise LaunchRefusedError(
                    LaunchRefusalReason.UNSAFE_TARGET,
                    f"Refusing to use unsafe checkout lock path: {write_root}: {error}",
                ) from error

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
