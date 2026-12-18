# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


import logging
import re
import threading
from types import SimpleNamespace

import pytest

from datadog_checks.base.utils.remote_queries import contract as rq_contract
from datadog_checks.base.utils.remote_queries import pages as rq_pages
from datadog_checks.base.utils.remote_queries import upload as rq_upload

from .helpers import (
    PageIntake,
    Uploads,
    as_session_request,
    bounded_delivery,
    descriptor,
    envelope_bound,
    make_writer,
)

LINE = b'["aaaaaaaa"]\n'


def feed_in_chunks(writer, data, size):
    for start in range(0, len(data), size):
        writer.feed(data[start : start + size])


def uploaded_rows(uploads):
    return [page.rows for page, _ in uploads.pages]


def test_descriptor_registration_happens_once_before_any_record(delivery, creds):
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads)
    writer.feed(LINE)
    writer.finish()
    assert uploads.descriptor_bodies == [rq_contract.descriptor_request_bytes(descriptor())]


def test_writer_gates_records_on_descriptor_registration(delivery, creds):
    """The registration gate fails closed before any record flows or the run finalizes."""
    uploads = Uploads(descriptor_failure=rq_contract.RemoteQueryFailure('upload_failed', 'invalid_argument'))
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        make_writer(delivery, creds, uploads)
    assert failure.value.code == 'upload_failed'
    assert len(uploads.descriptor_bodies) == 1
    assert uploads.pages == []
    assert uploads.finalize_calls == 0


def test_the_envelope_must_fit_max_file_bytes(delivery, creds):
    scoped = bounded_delivery(delivery, maxFileBytes=envelope_bound(delivery, 0) - 1, maxSchemaBytes=1)
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        make_writer(scoped, creds, Uploads())
    assert failure.value.code == 'max_file_bytes_exceeded'


@pytest.mark.parametrize('chunk_size', [1, 5, 1000])
def test_records_are_forwarded_byte_for_byte_across_block_boundaries(delivery, creds, chunk_size):
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads, csv=False)
    data = b''.join(b'["row %d"]\n' % index for index in range(20))
    feed_in_chunks(writer, data, chunk_size)
    writer.finish()

    [(page, payload)] = uploads.pages
    assert payload == data
    assert (page.batch_index, page.record_offset, page.source_bytes, page.rows) == (0, 0, len(data), 20)


@pytest.mark.parametrize('chunk_size', [1, 5, 1000])
def test_csv_records_keep_quoted_line_feeds_and_doubled_quotes_together(delivery, creds, chunk_size):
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads)
    data = b'1,"two\nlines"\n2,"say ""hi"""\n3,\n\n'
    feed_in_chunks(writer, data, chunk_size)
    writer.finish()

    [(page, payload)] = uploads.pages
    assert payload == data
    assert page.rows == 4


@pytest.mark.parametrize('csv', [False, True])
def test_a_stream_ending_inside_a_record_fails_closed(delivery, creds, csv):
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads, csv=csv)
    writer.feed(LINE + b'["incomplete"]')
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        writer.finish()
    assert failure.value.code == 'query_failed'
    assert uploads.pages == []
    assert uploads.finalize_calls == 0


def test_an_empty_line_fails_closed_unless_the_format_allows_it(delivery, creds):
    writer = make_writer(delivery, creds, Uploads(), csv=False)
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        writer.feed(LINE + b'\n' + LINE)
    assert failure.value.code == 'query_failed'

    # In CSV an empty line is a record: a NULL in a single-column result.
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads)
    writer.feed(b'\n')
    writer.finish()
    assert uploaded_rows(uploads) == [1]


@pytest.mark.parametrize('csv', [False, True])
def test_a_record_over_max_row_bytes_fails_closed_before_upload(delivery, creds, csv):
    # maxRowBytes is 64, LF included.
    complete = b'["' + b'x' * 60 + b'"]\n'
    open_tail = b'["' + b'x' * 63
    assert len(complete) == len(open_tail) == 65

    make_writer(delivery, creds, Uploads(), csv=csv).feed(b'["' + b'x' * 59 + b'"]\n')

    for block in (complete, open_tail):
        uploads = Uploads()
        writer = make_writer(delivery, creds, uploads, csv=csv)
        with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
            writer.feed(block)
        assert failure.value.code == 'row_too_large'
        assert uploads.pages == []


@pytest.mark.parametrize(
    'row_overhead, expected_rows',
    # The target is 80% of maxFileBytes (1024), 819 bytes. A 13-byte record alone reaches it
    # at the 63rd; with 7 more estimated bytes per record, at the 41st.
    [(0, [63, 37]), (7, [41, 41, 18])],
)
def test_pages_close_when_source_bytes_plus_row_overhead_reach_the_fill_target(
    delivery, creds, row_overhead, expected_rows
):
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads, row_overhead=row_overhead)
    writer.feed(LINE * 100)
    writer.finish()

    assert uploaded_rows(uploads) == expected_rows
    assert [payload for _, payload in uploads.pages] == [LINE * rows for rows in expected_rows]
    assert uploads.finalize_expected_counts == [len(expected_rows)]


def test_page_limits_fail_closed_without_partial_success(delivery, creds):
    # A row overhead this large makes every record close its page.
    max_pages_delivery = bounded_delivery(delivery, maxPages=1)
    uploads = Uploads()
    writer = make_writer(max_pages_delivery, creds, uploads, row_overhead=1000)
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        writer.feed(LINE * 2)
    assert failure.value.code == 'max_pages_exceeded'
    assert [page.batch_index for page, _ in uploads.pages] == [0]


def test_result_cap_counts_the_uploaded_source_bytes(delivery, creds):
    record = b'["' + b'x' * 55 + b'"]\n'

    def run(max_result_bytes):
        uploads = Uploads()
        scoped = bounded_delivery(delivery, maxFileBytes=150, maxSchemaBytes=1, maxResultBytes=max_result_bytes)
        writer = make_writer(scoped, creds, uploads, row_overhead=1000)
        writer.feed(record * 3)
        writer.finish()
        return uploads

    assert uploaded_rows(run(3 * len(record))) == [1, 1, 1]
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        run(3 * len(record) - 1)
    assert failure.value.code == 'max_result_bytes_exceeded'


def test_run_stats_count_acknowledged_pages_rows_and_source_bytes(delivery, creds):
    uploads = Uploads()
    stats = rq_contract.RemoteQueryRunStats()
    writer = make_writer(delivery, creds, uploads, stats=stats)
    writer.feed(LINE * 3)
    writer.finish()

    assert (stats.pages_emitted, stats.rows_emitted, stats.bytes_emitted) == (1, 3, 3 * len(LINE))
    assert uploads.finalize_expected_counts == [1]


@pytest.mark.parametrize('include_schema', [False, True])
def test_empty_result_semantics(delivery, creds, include_schema):
    uploads = Uploads()
    writer = make_writer(delivery, creds, uploads, include_schema=include_schema)
    writer.finish()
    assert uploads.finalize_expected_counts == [1]
    [(page, payload)] = uploads.pages
    assert payload == b''
    assert (page.rows, page.record_offset, page.source_bytes) == (0, 0, 0)


def reject_pages_over_two_rows(page):
    if page.rows > 2:
        return rq_contract.RemoteQueryFailure(
            rq_upload.REMOTE_QUERY_RESULT_FILE_TOO_LARGE_ERROR_CODE, 'intake would exceed maxFileBytes'
        )
    return None


def test_result_file_too_large_splits_and_retries_the_same_page_index(delivery, creds):
    uploads = Uploads(put_failure=reject_pages_over_two_rows)
    writer = make_writer(delivery, creds, uploads)
    writer.feed(LINE * 4)
    writer.finish()

    # The rejected four-record page is split: the same index is retried with fewer records,
    # and the tail becomes the next page, preserving record order without requerying.
    assert [(page.batch_index, page.rows) for page, _ in uploads.put_attempts] == [(0, 4), (0, 2), (1, 2)]
    assert [(page.rows, page.record_offset, payload) for page, payload in uploads.pages] == [
        (2, 0, LINE * 2),
        (2, 2, LINE * 2),
    ]
    assert uploads.finalize_expected_counts == [2]


def test_result_file_too_large_on_a_single_record_fails_closed(delivery, creds):
    uploads = Uploads(
        put_failure=lambda page: rq_contract.RemoteQueryFailure(
            rq_upload.REMOTE_QUERY_RESULT_FILE_TOO_LARGE_ERROR_CODE, 'intake would exceed maxFileBytes'
        )
    )
    writer = make_writer(delivery, creds, uploads)
    writer.feed(LINE)
    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        writer.finish()
    assert failure.value.code == 'row_too_large'
    assert uploads.finalize_calls == 0


def test_failed_upload_releases_the_buffered_page(delivery, creds):
    uploads = Uploads(put_failure=lambda page: rq_contract.RemoteQueryFailure('upload_failed', 'unavailable'))
    writer = make_writer(delivery, creds, uploads)
    writer.feed(LINE)
    with pytest.raises(rq_contract.RemoteQueryFailure):
        writer.finish()
    writer.discard()


def test_source_page_body_streams_chunks_and_never_pins_the_buffer():
    """The upload body view copies only the chunk each read asks for, reports its exact
    remaining length through requests' own super_len, rewinds on seek(0), and never holds a
    buffer export between calls — so the writer can compact the buffer after any read."""
    import requests

    buf = bytearray(b'0123456789')
    body = rq_pages._SourcePageBody(buf, 6)
    assert requests.utils.super_len(body) == 6
    assert body.read(2) == b'01'
    assert requests.utils.super_len(body) == 4
    body.seek(0)
    assert body.read() == b'012345'
    body.seek(-2, 2)
    assert body.tell() == 4
    assert body.read() == b'45'
    body.seek(0)
    chunk = body.read(3)
    # A retained chunk is a copy, not a view: compacting the shared buffer stays possible.
    del buf[:6]
    assert chunk == b'012'


def test_page_prefix_emits_valid_non_ascii_as_raw_utf8():
    prefix = rq_pages.page_prefix(
        run_id='rün-1',
        task_id='täsk-1',
        record_offset=3,
        agent_hostname='agent-hôte',
        schema_json=None,
    )
    assert prefix.startswith(b'{"contract_version":"1.0.0","crawl_id":"r\xc3\xbcn-1",')
    assert b'"task_id":"t\xc3\xa4sk-1"' in prefix
    assert b'"agent_hostname":"agent-h\xc3\xb4te"' in prefix
    assert b'"data":[' in prefix
    assert b'\\u' not in prefix


def test_finalize_abort_and_test_drive_routing(monkeypatch, creds):
    import requests

    calls = []

    def request(method, url, headers, data, timeout):
        calls.append((method, url, headers, data))
        return SimpleNamespace(status_code=204, content=b'')

    monkeypatch.setattr(requests.Session, 'request', as_session_request(request))
    creds = rq_upload.UploadCredentials(creds.base_url, creds.upload_id, creds.api_key, 'test-intake')
    client = rq_upload.RequestsUploadClient()
    client.finalize_run(creds, 3)
    client.abort(creds)
    assert [call[1] for call in calls] == [
        'https://intake.example/uploads/upload-1/finalize',
        'https://intake.example/uploads/upload-1/abort',
    ]
    # Finalize declares the accepted page count; abort stays an empty body.
    assert calls[0][3] == b'{"expected_page_count":3}'
    assert calls[1][3] == b'{}'
    assert all(method == 'POST' and headers['test-drive-test-intake'] == '1' for method, _, headers, _ in calls)


def test_split_pages_are_each_compressed_on_their_own(monkeypatch, delivery, creds):
    import requests

    intake = PageIntake(max_rows=2)
    monkeypatch.setattr(requests.Session, 'request', as_session_request(intake))
    writer = make_writer(delivery, creds, rq_upload.RequestsUploadClient())
    record = b'["' + b'a' * 50 + b'"]\n'
    writer.feed(record * 4)
    writer.finish()

    # The four-record page is refused as too large; its two halves go out as pages 0 and 1.
    assert [headers['X-DD-Source-Page-Rows'] for headers, *_ in intake.attempts] == ['4', '2', '2']
    assert [headers['X-DD-Record-Offset'] for headers, *_ in intake.accepted] == ['0', '2']
    assert [decoded for _, _, decoded, _ in intake.accepted] == [record * 2, record * 2]
    for headers, wire, decoded, _ in intake.accepted:
        assert headers['Content-Encoding'] == 'gzip'
        assert len(wire) < len(decoded)


def test_acknowledged_pages_log_one_debug_line_without_content(monkeypatch, caplog, delivery, creds):
    import requests

    monkeypatch.setattr(requests.Session, 'request', as_session_request(PageIntake()))
    writer = make_writer(delivery, creds, rq_upload.RequestsUploadClient())
    writer.feed((b'["secret-value-' + b'a' * 30 + b'"]\n') * 3)
    with caplog.at_level(logging.DEBUG, logger=rq_pages.LOGGER.name):
        writer.finish()

    lines = [record.getMessage() for record in caplog.records if 'page_uploaded' in record.getMessage()]
    assert len(lines) == 1
    assert re.fullmatch(
        r'Remote query page_uploaded crawl_id=run-1 task_id=task-1 upload_id=upload-1 page=0 rows=3 bytes=\d+ '
        r'sent_bytes=\d+ encoding=gzip compress_ms=\d+\.\d upload_ms=\d+\.\d gzip_not_smaller=False',
        lines[0],
    )
    assert 'secret-value' not in lines[0]


def _upload_worker_threads():
    return [thread for thread in threading.enumerate() if thread.name.startswith('remote-query-upload')]


def test_feed_pipelines_next_page_while_previous_upload_is_in_flight(delivery, creds):
    page0_started = threading.Event()
    release_page0 = threading.Event()
    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0

    class GatedUploads(Uploads):
        def put_source_page(self, creds, page, body):
            nonlocal in_flight, max_in_flight
            with lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            try:
                if page.batch_index == 0:
                    page0_started.set()
                    assert release_page0.wait(timeout=5), 'page 0 upload was not released'
                # Reading after release proves feeding page 1 never mutated page 0's detached buffer.
                return super().put_source_page(creds, page, body)
            finally:
                with lock:
                    in_flight -= 1

    uploads = GatedUploads()
    records = [b'["row-%04d"]\n' % i for i in range(6)]
    stats = rq_contract.RemoteQueryRunStats()
    # Two 13-byte records plus 410 bytes overhead each reach the 819-byte target (846 >= 819).
    writer = make_writer(delivery, creds, uploads, stats=stats, row_overhead=410)

    # Include a partial record of page 1 in the same feed call that closes page 0.
    writer.feed(records[0] + records[1] + records[2][:5])
    assert page0_started.wait(timeout=5)
    # Page 0 is still blocked inside put_source_page, yet feed() continues framing page 1.
    writer.feed(records[2][5:])
    assert not release_page0.is_set()

    release_page0.set()
    writer.feed(records[3] + records[4] + records[5])
    writer.finish()

    assert max_in_flight == 1
    assert [(page.batch_index, page.record_offset, page.rows, payload) for page, payload in uploads.pages] == [
        (0, 0, 2, records[0] + records[1]),
        (1, 2, 2, records[2] + records[3]),
        (2, 4, 2, records[4] + records[5]),
    ]
    assert uploads.finalize_expected_counts == [3]
    assert (stats.pages_emitted, stats.rows_emitted, stats.bytes_emitted) == (3, 6, sum(len(r) for r in records))


def test_pipelined_split_completes_detached_page_before_starting_next_page(delivery, creds):
    records = [b'["row-%04d"]\n' % i for i in range(9)]
    uploads = Uploads(put_failure=reject_pages_over_two_rows)
    # Four 13-byte records plus 200 bytes overhead each reach the 819-byte target (852 >= 819).
    writer = make_writer(delivery, creds, uploads, row_overhead=200)

    writer.feed(b''.join(records[:8]))
    writer.feed(records[8])
    writer.finish()

    assert [(page.batch_index, page.rows) for page, _ in uploads.put_attempts] == [
        (0, 4),
        (0, 2),
        (1, 2),
        (2, 4),
        (2, 2),
        (3, 2),
        (4, 1),
    ]
    assert [(page.batch_index, page.record_offset, page.rows, payload) for page, payload in uploads.pages] == [
        (0, 0, 2, records[0] + records[1]),
        (1, 2, 2, records[2] + records[3]),
        (2, 4, 2, records[4] + records[5]),
        (3, 6, 2, records[6] + records[7]),
        (4, 8, 1, records[8]),
    ]
    assert uploads.finalize_expected_counts == [5]


@pytest.mark.parametrize('trigger', ['next_page', 'finish'])
def test_background_upload_error_propagates_on_next_page_or_finish(delivery, creds, trigger):
    uploads = Uploads(
        put_failure=lambda page: (
            rq_contract.RemoteQueryFailure('upload_failed', 'unavailable') if page.batch_index == 0 else None
        )
    )
    writer = make_writer(delivery, creds, uploads, row_overhead=1000)
    writer.feed(LINE)

    with pytest.raises(rq_contract.RemoteQueryFailure) as failure:
        if trigger == 'next_page':
            writer.feed(LINE)
        else:
            writer.finish()
    assert failure.value.code == 'upload_failed'
    assert uploads.pages == []
    assert len(uploads.put_attempts) == 1
    assert uploads.finalize_calls == 0


def test_worker_thread_lifecycle_across_single_page_finish_and_discard(delivery, creds):
    caller_thread = threading.current_thread()

    class RecordingUploads(Uploads):
        def __init__(self):
            super().__init__()
            self.upload_threads = []

        def put_source_page(self, creds, page, body):
            self.upload_threads.append(threading.current_thread())
            return super().put_source_page(creds, page, body)

    # Empty and single-page runs never need a background upload thread.
    for payload in (b'', LINE):
        uploads = RecordingUploads()
        writer = make_writer(delivery, creds, uploads)
        if payload:
            writer.feed(payload)
        writer.finish()
        assert uploads.upload_threads == [caller_thread]
        assert _upload_worker_threads() == []

    # Multi-page finish() joins and shuts down the background worker cleanly.
    writer = make_writer(delivery, creds, Uploads(), row_overhead=1000)
    writer.feed(LINE * 3)
    writer.finish()
    assert _upload_worker_threads() == []

    # discard() joins an in-flight failing upload without raising and leaves no live worker.
    page0_started = threading.Event()
    release_page0 = threading.Event()
    upload_done = threading.Event()

    class FailingGatedUploads(Uploads):
        def put_source_page(self, creds, page, body):
            page0_started.set()
            assert release_page0.wait(timeout=5), 'in-flight upload was not released'
            upload_done.set()
            raise rq_contract.RemoteQueryFailure('upload_failed', 'unavailable')

    writer = make_writer(delivery, creds, FailingGatedUploads(), row_overhead=1000)
    writer.feed(LINE)
    assert page0_started.wait(timeout=5)

    discard_errors = []

    def run_discard():
        try:
            writer.discard()
        except BaseException as exc:
            discard_errors.append(exc)

    discard_thread = threading.Thread(target=run_discard)
    discard_thread.start()
    release_page0.set()
    discard_thread.join(timeout=5)

    assert not discard_thread.is_alive()
    assert upload_done.is_set()
    assert discard_errors == []
    assert _upload_worker_threads() == []


def test_discard_stops_remaining_result_file_too_large_splits(delivery, creds):
    first_split_started = threading.Event()
    release_first_split = threading.Event()

    class SplittingGatedUploads(Uploads):
        def put_source_page(self, creds, page, body):
            if page.rows > 1:
                raise rq_contract.RemoteQueryFailure('result_file_too_large', 'too large')
            first_split_started.set()
            assert release_first_split.wait(timeout=5), 'split upload was not released'
            return super().put_source_page(creds, page, body)

    uploads = SplittingGatedUploads()
    # Target fits 4 rows in page 0; SplittingGatedUploads splits them down to 1-row uploads.
    writer = make_writer(delivery, creds, uploads, row_overhead=250)
    writer.feed(LINE * 4)
    assert first_split_started.wait(timeout=5)

    discard_thread = threading.Thread(target=writer.discard)
    discard_thread.start()
    # Give discard() a moment to enter _shutdown() and set _stopped before releasing split 0.
    while not writer._stopped.is_set():
        pass
    release_first_split.set()
    discard_thread.join(timeout=5)

    assert not discard_thread.is_alive()
    # Only the in-flight first split finished; the remaining 3 rows were not uploaded.
    assert len(uploads.pages) == 1
    assert _upload_worker_threads() == []
