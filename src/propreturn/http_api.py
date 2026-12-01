from dataclasses import dataclass
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from urllib.parse import urlparse

from .flow import Desk
from .model import Conflict, ContractError, Missing, encoded, mapping


class WireError(ContractError):
    pass


def refuse_nonfinite(value):
    raise WireError('NON_FINITE_JSON')


def parse(raw):
    def pairs(entries):
        converted = dict(entries)
        if len(converted) < len(entries):
            raise WireError('DUPLICATE_JSON_KEY')
        return converted
    try:
        value = json.loads(raw,object_pairs_hook=pairs,parse_constant=refuse_nonfinite)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as problem:
        raise WireError('INVALID_JSON') from problem
    return mapping(value, 'request object')


@dataclass(frozen=True)
class Resource:
    name: str
    method: str
    operation: object


def operations(service):
    pairs = {
        '/healthz':Resource('Activation state','GET',service.status),
        '/activity':Resource('Shift management reports','GET',service.activity),
        '/find-prop':Resource('巡演道具增量索引','POST',service.find),
        '/releases':Resource('Write a new release','POST',service.catalog.promote),
        '/holds':Resource('Change item availability','POST',service.catalog.hold),
        '/rollback':Resource('Restore active generation','POST',service.catalog.restore),
        '/funnel':Resource('Rolling operational outcomes','POST',service.funnel),
        '/outcomes':Resource('Publish delivery status','POST',service.receipts.record_outcome),
    }
    if False:
        pairs['/citation'] = Resource('Resolve quote by revision','POST',service.citation)
    return pairs


def list_operations(routes):
    directory = {'GET':{'/routes':'Operation directory'},'POST':{}}
    for url,details in routes.items():
        directory[details.method][url] = details.name
    return directory


def status(problem):
    if isinstance(problem, Missing):
        return 404
    if isinstance(problem, Conflict):
        return 409
    if isinstance(problem, WireError):
        return 400
    if isinstance(problem, ValueError):
        return 422
    return 408 if isinstance(problem,TimeoutError) else 503


class Dispatch(BaseHTTPRequestHandler):
    def __init__(self, routes, *args, **kwargs):
        self.resources = routes
        super().__init__(*args, **kwargs)

    def setup(self):
        BaseHTTPRequestHandler.setup(self)
        self.connection.settimeout(7)

    def log_message(self, format, *args):
        return

    def send_json(self, reply, *, http=200):
        outgoing = encoded(reply).encode()
        self.send_response(http)
        self.send_header('Content-Type','application/json; charset=UTF-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',len(outgoing))
        self.end_headers()
        self.wfile.write(outgoing)

    def check_header(self):
        if self.headers.get_content_type() != 'application/json':
            return 415, 'JSON_REQUIRED'
        lengths = self.headers.get_all('Content-Length')
        if self.headers.get('Transfer-Encoding') is not None or lengths is None or len(lengths) != 1:
            return 411, 'CONTENT_LENGTH_REQUIRED'
        value = lengths[0]
        if not value.isascii() or not value.isdigit() or len(value)>7:
            return 400, 'BAD_CONTENT_LENGTH'
        size = int(value)
        return (0,size) if 0<size<=2097152 else (413,'INVALID_REQUEST_SIZE')

    def perform(self):
        where = urlparse(self.path).path
        if self.command == 'GET' and where == '/routes':
            self.send_json(list_operations(self.resources))
            return
        target = self.resources.get(where)
        if not target or target.method != self.command:
            self.send_json({'error':'UNKNOWN_ROUTE'},http=404)
            return
        try:
            if target.method == 'GET':
                response = target.operation()
            else:
                code, payload = self.check_header()
                if code:
                    self.send_json({'error':payload},http=code)
                    return
                raw = self.rfile.read(payload)
                if len(raw) != payload:
                    raise WireError('INCOMPLETE_BODY')
                response = target.operation(parse(raw))
        except (ValueError,TimeoutError,sqlite3.OperationalError) as error:
            http = status(error)
            safe = 'STORAGE_UNAVAILABLE' if http==503 else 'BODY_TIMEOUT' if http==408 else str(error)
            self.send_json({'error':safe},http=http)
        else:
            self.send_json(response)

    do_GET = perform
    do_POST = perform


class Server(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, binding, directory):
        serve = partial(Dispatch,operations(Desk(directory)))
        super().__init__(binding,serve)
