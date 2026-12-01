from dataclasses import dataclass

from ..model import integer, identifier, mapping, sequence, strings
from .contracts import Window


@dataclass(frozen=True)
class Quarantine:
    key: str
    max_revision: int
    window: Window
    region: str


def compile_rules(settings):
    grouped = {}
    registry = sequence(settings.get('recalls', []), 'recalls', 200)
    for raw in registry:
        info = mapping(raw, 'recall')
        key = identifier(info.get('key'), 'recall key')
        entry = Quarantine(key, integer(info.get('through'), 'through revision', 1),
                           Window.parse(info.get('window', [0, 2**53-1])),
                           identifier(info.get('region','all'), 'recall region'))
        grouped.setdefault(key, []).append(entry)
    exempt = frozenset(strings(settings.get('review_roles', ['inspector']), 'review roles'))
    return grouped, exempt


def active_recall(row, request, rules):
    for notice in rules.get(row['key'], ()):
        if notice.region not in ('all', request.region):
            continue
        if notice.window.includes(request.at) and row['revision'] <= notice.max_revision:
            return True
    return False


def endorsed(row, window, permitted_roles):
    marks = row['attributes'].get('reinstatements')
    if marks is None:
        return True
    for raw in sequence(marks,'reinstatements',30):
        seal = mapping(raw,'reinstatement')
        serial = integer(seal.get('revision'),'applicable revision',1)
        if serial != row['revision']:
            continue
        effective = Window.parse(seal.get('window',[0,2**53-1]))
        authority = identifier(seal.get('by'),'signing office')
        if effective.includes(window) and authority in permitted_roles:
            return True
    return False


def evaluate(row, request, rules):
    notices, review_roles = rules
    if active_recall(row, request, notices):
        return 'RECALL_NOTICE'
    info = row['attributes']
    disposition = info.get('disposition', 'released')
    if disposition == 'quarantine':
        return 'AWAITING_DISPOSITION'
    if disposition == 'review' and not set(request.roles).intersection(review_roles):
        return 'REVIEW_REQUIRED'
    if disposition not in ('released','review'):
        return 'UNKNOWN_DISPOSITION'
    clearance = info.get('clearance_revision', row['revision'])
    if type(clearance) is not int or clearance < row['revision']:
        return 'STALE_CLEARANCE'
    if not endorsed(row, request.at, review_roles):
        return 'UNSIGNED_REINSTATEMENT'
    return None
