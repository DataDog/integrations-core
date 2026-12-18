# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


"""Remote query pages."""

from __future__ import annotations

import logging
import threading
from array import array
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor

from .contract import (
    REMOTE_QUERY_PAGE_CONTRACT_VERSION,
    RemoteQueryFailure,
    RemoteQueryResultDelivery,
    RemoteQueryRunStats,
    RemoteQueryUploadDescriptor,
    SourcePageUploadMetadata,
    canonical_json_bytes,
    descriptor_request_bytes,
    descriptor_schema_bytes,
)
from .tracing import NULL_PRODUCER_TRACING, RemoteQueryProducerTracing
from .upload import (
    REMOTE_QUERY_RESULT_FILE_TOO_LARGE_ERROR_CODE,
    SourcePageUploadReport,
    UploadClient,
    UploadCredentials,
)

LOGGER = logging.getLogger(__name__)


PAGE_SUFFIX = b']}'


REMOTE_QUERY_REDACTED_MARKER_TOKEN = b'"[REDACTED]"'


def page_prefix(
    *,
    run_id: str,
    task_id: str,
    record_offset: int,
    agent_hostname: str,
    schema_json: bytes | None,
) -> bytes:
    """The envelope bytes through the opening of `data`, with no trailing space."""
    head = b''.join(
        (
            b'{"contract_version":',
            canonical_json_bytes(REMOTE_QUERY_PAGE_CONTRACT_VERSION),
            b',"crawl_id":',
            canonical_json_bytes(run_id),
            b',"task_id":',
            canonical_json_bytes(task_id),
            b',"record_offset":%d,"agent_hostname":' % record_offset,
            canonical_json_bytes(agent_hostname),
            b',',
        )
    )
    parts = [head]
    if schema_json is not None:
        parts.append(b'"schema":')
        parts.append(schema_json)
        parts.append(b',')
    parts.append(b'"data":[')
    return b''.join(parts)


class _SourcePageBody:
    """A seekable read-only view over the active page buffer's first `end` bytes."""

    __slots__ = ('_buf', '_end', '_pos')

    def __init__(self, buf: bytearray, end: int):
        self._buf = buf
        self._end = end
        self._pos = 0

    def read(self, amount: int | None = -1) -> bytes:
        if amount is None or amount < 0:
            amount = self._end - self._pos
        else:
            amount = max(0, min(amount, self._end - self._pos))
        data = bytes(memoryview(self._buf)[self._pos : self._pos + amount])
        self._pos += amount
        return data

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        elif whence == 2:
            self._pos = self._end + offset
        else:
            raise ValueError('invalid whence ({!r}, should be 0, 1 or 2).'.format(whence))
        self._pos = max(0, min(self._pos, self._end))
        return self._pos

    def tell(self) -> int:
        return self._pos

    def __iter__(self):
        # requests streams a body that exposes `__iter__`; the HTTP sender consumes the
        # body through `read` alone, so iteration itself never happens.
        raise TypeError('the source-page body is a byte stream, not an iterable.')


class PageUploader:
    """Upload complete records; retry oversized pages at a record boundary.

    Callers own their buffers and supply record ends. Statistics count uploaded source bytes.
    """

    def __init__(
        self,
        delivery: RemoteQueryResultDelivery,
        creds: UploadCredentials,
        client: UploadClient,
        descriptor: RemoteQueryUploadDescriptor,
        guard: Callable[[], None],
        stats: RemoteQueryRunStats,
        tracing: RemoteQueryProducerTracing | None = None,
    ):
        self.delivery, self.creds, self.client = delivery, creds, client
        self.descriptor, self.guard, self.stats = descriptor, guard, stats
        self.tracing = tracing if tracing is not None else NULL_PRODUCER_TRACING
        self.schema_json = descriptor_schema_bytes(descriptor)
        limits = delivery.limits
        if len(descriptor.columns) > limits.max_columns:
            raise RemoteQueryFailure('max_columns_exceeded', 'Descriptor exceeds maxColumns.')
        if self.schema_json is not None and len(self.schema_json) > limits.max_schema_bytes:
            raise RemoteQueryFailure('max_schema_bytes_exceeded', 'Encoded schema exceeds maxSchemaBytes.')
        envelope = page_prefix(
            run_id=delivery.run_id,
            task_id=delivery.task_id,
            record_offset=0,
            agent_hostname=descriptor.agent_hostname,
            schema_json=self.schema_json,
        )
        if len(envelope) + len(PAGE_SUFFIX) > limits.max_file_bytes:
            raise RemoteQueryFailure(
                'max_file_bytes_exceeded', 'The repeated schema plus the minimal page envelope exceeds maxFileBytes.'
            )
        body = descriptor_request_bytes(descriptor)
        client.register_descriptor(creds, body)

    def upload(self, buffer: bytearray, record_ends: Sequence[int]) -> tuple[int, int]:
        """Return the accepted record count and byte count; leave the buffer untouched."""
        stats, limits = self.stats, self.delivery.limits
        if stats.pages_emitted >= limits.max_pages:
            raise RemoteQueryFailure('max_pages_exceeded', 'Page count reached maxPages.')
        count = len(record_ends)
        while True:
            end = record_ends[count - 1] if count else 0
            if stats.bytes_emitted + end > limits.max_result_bytes:
                raise RemoteQueryFailure('max_result_bytes_exceeded', 'Result pages exceed maxResultBytes.')
            page = SourcePageUploadMetadata(stats.pages_emitted, stats.rows_emitted, end, count)
            try:
                self.guard()
                report = self.client.put_source_page(self.creds, page, _SourcePageBody(buffer, end))
            except RemoteQueryFailure as error:
                if error.code != REMOTE_QUERY_RESULT_FILE_TOO_LARGE_ERROR_CODE:
                    raise
                if count <= 1:
                    raise RemoteQueryFailure(
                        'row_too_large', 'A single record exceeds the result file size limit.'
                    ) from None
                count //= 2
                continue
            if report is not None:
                self._log_page(page.batch_index, count, end, report)
            stats.pages_emitted += 1
            stats.rows_emitted += count
            stats.bytes_emitted += end
            # The root span's time_to_first_page_ms counts the first recorded page.
            self.tracing.note_page_acknowledged()
            return count, end

    def _log_page(self, index: int, rows: int, page_bytes: int, report: SourcePageUploadReport) -> None:
        """Log one acknowledged page: identifiers, sizes, and timings, never its content."""
        LOGGER.debug(
            'Remote query page_uploaded crawl_id=%s task_id=%s upload_id=%s page=%d rows=%d bytes=%d sent_bytes=%d '
            'encoding=%s compress_ms=%.1f upload_ms=%.1f gzip_not_smaller=%s',
            self.delivery.run_id,
            self.delivery.task_id,
            self.delivery.upload_id,
            index,
            rows,
            page_bytes,
            report.sent_bytes,
            report.encoding,
            report.compress_ms,
            report.upload_ms,
            report.gzip_not_smaller,
        )

    def finalize(self) -> None:
        # The finalize span is also the injection parent of the finalize requests.
        with self.tracing.finalize_span():
            self.client.finalize_run(self.creds, self.stats.pages_emitted)


class NativePageWriter:
    """Frame a native LF-terminated record stream into pages without decoding values.

    Feed the stream in blocks of any size. Records stay in one buffer, so a page keeps its bytes
    for a replayed upload. A page closes once its source bytes plus `row_overhead` per record
    reach 80% of maxFileBytes. Closed pages upload in order on one background thread while the
    next page fills, keeping at most one upload in flight and two pages buffered.

    With `csv`, an LF inside a quoted field does not end a record: quote parity is kept across
    block boundaries, doubled quotes included. Without it every LF ends a record, and an empty
    line fails the run.
    """

    def __init__(
        self,
        delivery: RemoteQueryResultDelivery,
        creds: UploadCredentials,
        client: UploadClient,
        descriptor: RemoteQueryUploadDescriptor,
        guard: Callable[[], None],
        stats: RemoteQueryRunStats,
        tracing: RemoteQueryProducerTracing | None = None,
        *,
        csv: bool = True,
        row_overhead: int = 0,
    ):
        self._uploader = PageUploader(delivery, creds, client, descriptor, guard, stats, tracing)
        self._guard = guard
        self._csv = csv
        self._row_overhead = row_overhead
        self._max_row_bytes = delivery.limits.max_row_bytes
        self._target = delivery.limits.max_file_bytes * 4 // 5
        self._buf = bytearray()
        self._record_ends = array('q')
        self._scan_pos = self._record_start = self._quote_parity = 0
        # Lazily created on the first full page so 0-row and single-page runs stay thread-free.
        self._executor: ThreadPoolExecutor | None = None
        self._pending: Future[None] | None = None
        self._stopped = threading.Event()

    def feed(self, block: bytes | bytearray | memoryview) -> None:
        try:
            self._guard()
            buf = self._buf
            buf += block
            pos, start, parity = self._scan_pos, self._record_start, self._quote_parity
            while True:
                end = buf.find(b'\n', pos)
                if end < 0:
                    break
                if self._csv:
                    parity ^= buf.count(b'"', pos, end) & 1
                elif end == start:
                    raise RemoteQueryFailure('query_failed', 'The result stream carried an empty line.')
                pos = end + 1
                if parity:
                    continue
                if pos - start > self._max_row_bytes:
                    raise RemoteQueryFailure('row_too_large', 'A single native record exceeds maxRowBytes.')
                self._record_ends.append(pos)
                start = pos
                if pos + len(self._record_ends) * self._row_overhead >= self._target:
                    self._close_page()
                    buf = self._buf
                    pos = start = 0
            if self._csv:
                parity ^= buf.count(b'"', pos) & 1
            self._scan_pos, self._record_start, self._quote_parity = len(buf), start, parity
            if len(buf) - start > self._max_row_bytes:
                raise RemoteQueryFailure('row_too_large', 'A single native record exceeds maxRowBytes.')
        except BaseException:
            self._shutdown()
            raise

    def _upload_all(self, buf: bytearray, record_ends: array) -> None:
        """Upload every record in one detached page in order, looping when intake splits it."""
        while record_ends and not self._stopped.is_set():
            count, consumed = self._uploader.upload(buf, record_ends)
            if count == len(record_ends):
                break
            del buf[:consumed]
            record_ends = array('q', (end - consumed for end in record_ends[count:]))

    def _wait_pending(self) -> None:
        pending = self._pending
        if pending is None:
            return
        self._pending = None
        pending.result()

    def _shutdown(self) -> None:
        self._stopped.set()
        self._pending = None
        executor = self._executor
        if executor is not None:
            self._executor = None
            executor.shutdown(wait=True)

    def _close_page(self) -> None:
        # Pipeline 1 page ahead: wait for the previous upload before handing off the next so
        # batch_index stays strictly sequential, memory stays bounded to two pages, and
        # UploadClient is never accessed concurrently.
        self._uploader.tracing.exit_fetch()
        self._wait_pending()
        if self._uploader.stats.pages_emitted >= self._uploader.delivery.limits.max_pages:
            raise RemoteQueryFailure('max_pages_exceeded', 'Page count reached maxPages.')
        page_buf = self._buf
        page_ends = self._record_ends
        consumed = page_ends[-1]
        self._buf = page_buf[consumed:]
        del page_buf[consumed:]
        self._record_ends = array('q')
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='remote-query-upload')
        self._pending = self._executor.submit(self._upload_all, page_buf, page_ends)

    def finish(self) -> None:
        try:
            if len(self._buf) != self._record_start:
                raise RemoteQueryFailure('query_failed', 'The stream ended before the open native record was complete.')
            self._wait_pending()
            if self._record_ends:
                self._upload_all(self._buf, self._record_ends)
                self._buf.clear()
                del self._record_ends[:]
            elif not self._uploader.stats.pages_emitted:
                self._uploader.upload(self._buf, ())
            self._uploader.finalize()
        finally:
            self._shutdown()

    def discard(self) -> None:
        self._shutdown()
        self._buf.clear()
        del self._record_ends[:]
        self._scan_pos = self._record_start = self._quote_parity = 0
