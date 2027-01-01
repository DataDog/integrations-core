from __future__ import annotations

import json
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def build_rows() -> list[dict[str, Any]]:
    now = int(time.time())
    plugin_types = ('active', 'passive', 'compliance')
    rows = []
    for index in range(5000):
        plugin_type = plugin_types[index % len(plugin_types)]
        repository_id = index % 3 + 1
        rows.append(
            {
                'pluginID': str(10000 + index % 50),
                'pluginName': f'Mock finding {index}',
                'family': {'id': str(index % 10), 'name': 'Mock family', 'type': plugin_type},
                'severity': {'id': str(index % 4 + 1), 'name': 'Mock severity'},
                'ip': f'192.0.2.{index % 250 + 1}',
                'dnsName': f'host-{index % 100}.example.test',
                'hostUUID': f'host-{index % 100}',
                'vulnUUID': f'vuln-{index}',
                'port': '443',
                'protocol': 'TCP',
                'firstSeen': str(now - 20 * 86400),
                'lastSeen': str(now - (index % 10) * 86400),
                'lastMitigated': str(now - (index % 5) * 86400),
                'hasBeenMitigated': '1' if index % 10 == 0 else '0',
                'repository': {'id': str(repository_id), 'name': f'Repository {repository_id}'},
                'pluginText': f'Mock plugin output {index}',
            }
        )
    return rows


ROWS = build_rows()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, payload: dict[str, object]) -> None:
        encoded = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _authenticated(self) -> bool:
        return self.headers.get('x-apikey') == 'accesskey=access-key; secretkey=secret-key;'

    def do_GET(self) -> None:
        if not self._authenticated():
            self._send(401, {'error_msg': 'invalid API key'})
        elif self.path == '/rest/system':
            self._send(200, {'response': {'version': '6.5.0'}})
        else:
            self._send(404, {'error_msg': 'not found'})

    def do_POST(self) -> None:
        if not self._authenticated():
            self._send(401, {'error_msg': 'invalid API key'})
            return
        if self.path != '/rest/analysis':
            self._send(404, {'error_msg': 'not found'})
            return

        length = int(self.headers.get('content-length', '0'))
        payload = json.loads(self.rfile.read(length))
        query = payload['query']
        filters = {item['filterName']: item['value'] for item in query.get('filters', [])}
        source_type = payload['sourceType']
        rows = [row for row in ROWS if row['family']['type'] == filters.get('pluginType')]
        repository = filters.get('repository')
        if repository:
            rows = [row for row in rows if row['repository']['id'] == str(repository['id'])]
        if source_type == 'patched':
            rows = [row for row in rows if row['hasBeenMitigated'] == '1']

        timestamp_name = 'lastMitigated' if source_type == 'patched' else 'lastSeen'
        days = int(filters.get(timestamp_name, '0:30').split(':')[1])
        threshold = int(time.time()) - days * 86400
        rows = [row for row in rows if int(row[timestamp_name]) >= threshold]
        start = int(query['startOffset'])
        end = int(query['endOffset'])
        page = rows[start:end]
        self._send(
            200,
            {
                'response': {
                    'results': page,
                    'returnedRecords': str(len(page)),
                    'totalRecords': str(len(rows)),
                }
            },
        )


server = ThreadingHTTPServer(('0.0.0.0', 8443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain('server.pem', 'server.key')
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
