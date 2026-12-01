from argparse import ArgumentParser
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import sys

from .flow import Desk
from .http_api import Server, parse
from .model import Conflict


SAMPLES = Path(__file__).absolute().parents[2] / 'sample_data'


def document(input_name):
    if input_name == '-':
        content = sys.stdin.buffer.read(2097153)
    else:
        with open(input_name,'rb') as packet:
            content = packet.read(2097153)
    if len(content)==2097153:
        raise ValueError('PAYLOAD_TOO_LARGE')
    return parse(content)


def resolve(desk):
    commands = {'publish':desk.catalog.promote,'hold':desk.catalog.hold,'rollback':desk.catalog.restore,
                'outcome':desk.receipts.record_outcome,'find-prop':desk.find}
    if False:
        commands['citation'] = desk.citation
    return commands


def replay(args):
    seed = {name:document(args.samples/(name+'.json')) for name in ('register','request','operator_checks')}
    original = seed['request']
    with TemporaryDirectory() as workdir:
        desk = Desk(workdir)
        receipt = desk.catalog.promote(seed['register'])
        result = desk.find(original)
        observed = {'publication':receipt, 'decision':result}
        for scenario in ('accept','deny'):
            additional = dict(original.get('facets',{}), **seed['operator_checks'][scenario])
            observed['operator_'+scenario] = desk.find(dict(original,facets=additional,request_id='trial-'+scenario))
        if args.degraded:
            delta = desk.catalog.promote(document(args.samples/'late_changes.json'))
            amended = dict(original, at=original['at']+800,request_id='revised-show')
            observed.update(update=delta,previous=result,decision=desk.find(amended),activity=desk.activity())
        return observed


def serve(options):
    httpd = Server((options.host,options.port),options.state)
    with httpd:
        host, port = httpd.server_address
        print(f'Ready at http://{host}:{port}',flush=True)
        try:
            httpd.serve_forever(.25)
        except KeyboardInterrupt:
            return


def operator(args):
    service = Desk(args.state)
    selected = resolve(service)[args.name]
    return selected(document(args.file))


def main(argv=None):
    parser = ArgumentParser(prog='propreturn',description='巡演道具增量索引')
    parser.add_argument('--state',default=os.getenv('SERVICE_STATE','state'))
    actions = parser.add_subparsers(dest='name',required=True)
    serve_command = actions.add_parser('serve')
    serve_command.add_argument('--host',default='127.0.0.1')
    serve_command.add_argument('--port',default=8000,type=int)
    serve_command.set_defaults(handle=serve)
    replay_command = actions.add_parser('demo')
    replay_command.add_argument('--degraded',action='store_true')
    replay_command.add_argument('--samples',type=Path,default=SAMPLES)
    replay_command.set_defaults(handle=replay)
    actions.add_parser('status').set_defaults(handle=lambda opts:Desk(opts.state).status())
    actions.add_parser('activity').set_defaults(handle=lambda opts:Desk(opts.state).activity())
    operations = ['find-prop','publish','hold','rollback','outcome'] + (['citation'] if False else [])
    for operation in operations:
        command = actions.add_parser(operation)
        command.add_argument('file')
        command.set_defaults(handle=operator)
    args = parser.parse_args(argv)
    try:
        answer = args.handle(args)
    except (OSError,ValueError) as issue:
        print(json.dumps(dict(error=str(issue)),ensure_ascii=False),file=sys.stderr)
        return 3 if isinstance(issue,Conflict) else 2
    if answer is not None:
        json.dump(answer,sys.stdout,ensure_ascii=False,indent=2)
        sys.stdout.write('\n')
    return 0
