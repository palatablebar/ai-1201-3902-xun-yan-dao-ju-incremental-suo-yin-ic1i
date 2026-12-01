from dataclasses import dataclass

from ..model import ContractError, identifier, integer, mapping, sequence, strings
from .contracts import ItemAssessment


@dataclass(frozen=True)
class MovementInstructions:
    latest_delivery: int
    move_states: tuple
    duplicate_grace: int


def settings(raw):
    return MovementInstructions(integer(raw.get('max_transport',21600),'max transport',60,604800),
                                strings(raw.get('move_states',['dispatch','arrive','inspect']),'states',8),
                                integer(raw.get('repeat_window',600),'repeat tolerance',0,3600))


@dataclass(frozen=True, order=True)
class Scan:
    time: int
    ordinal: int
    state: str
    depot: str


def movements(log, at):
    stamped = {}
    for entry in sequence(log,'transfer log',70):
        scan = mapping(entry,'movement')
        serial = integer(scan.get('sequence'),'scan order',1)
        seen = integer(scan.get('timestamp'),'scan time')
        if seen > at:
            continue
        item = Scan(seen,serial,identifier(scan.get('event'),'scan state'),identifier(scan.get('depot'),'depot'))
        former = stamped.get(serial)
        if former is not None and item != former:
            raise ContractError('CONTRADICTING_SCAN')
        stamped[serial] = item
    ordered = sorted(stamped.values(),key=lambda item:item.ordinal)
    if any(left.time > right.time for left,right in zip(ordered,ordered[1:])):
        raise ContractError('UNORDERED_CUSTODY')
    return ordered


def custody(scans, required, maximum, duplicate_grace):
    index = 0
    depot = None
    started = None
    last = None
    for event in scans:
        if last is not None and event.state == last.state and event.depot == last.depot and event.time-last.time<=duplicate_grace:
            continue
        last = event
        if index == len(required):
            index = 0
        if event.state != required[index]:
            return None, 'UNEXPECTED_CUSTODY_SCAN'
        if index == 0:
            started = event.time
        if event.time - started > maximum:
            return None, 'TRANSFER_OVERDUE'
        index += 1
        depot = event.depot
    if index != len(required):
        return None, 'INCOMPLETE_TRANSFER'
    return depot, ''


def packing_status(properties, depot, epoch):
    checkpoints = properties.get('containers')
    if checkpoints is None:
        return {'loaded_bins':0,'inspected_bins':0,'pending':0}
    container_list = sequence(checkpoints,'transport containers',40)
    tracked = {}
    for value in container_list:
        box = mapping(value,'transport container')
        key = identifier(box.get('seal'),'seal number')
        site = identifier(box.get('depot'),'inspection depot')
        inspected = integer(box.get('inspected_at'),'inspection time')
        if inspected>epoch or site!=depot:
            continue
        good = box.get('condition') == 'intact'
        if key not in tracked or inspected>tracked[key][0]:
            tracked[key]=(inspected,good)
        elif inspected==tracked[key][0] and not good:
            tracked[key]=(inspected,False)
    expected = integer(properties.get('expected_bins',0),'number of bins',0,40)
    clean = sum(ok for _,ok in tracked.values())
    return {'loaded_bins':expected,'inspected_bins':clean,'pending':max(0,expected-clean),
            'faulty_bins':len(tracked)-clean}


def transport_clock(scans, seen, depot):
    carriers = [(entry.ordinal,entry.time) for entry in scans if entry.depot == depot]
    if not carriers:
        return None
    scan, finish = carriers[-1]
    return {'source':scan,'age_seconds':seen-finish,'depot_events':len(carriers)}


def check(row, request, rule, route):
    source = row['attributes'].get('custody_scans')
    if source is None:
        return ItemAssessment(details={'transfer':'no_pending_movement'})
    scans = movements(source, request.at)
    if not scans or not rule.move_states:
        return ItemAssessment.refuse('AWAITING_FIRST_SCAN')
    depot, failure = custody(scans,rule.move_states,rule.latest_delivery,rule.duplicate_grace)
    if failure:
        return ItemAssessment.refuse(failure)
    requested = request.facets.get('depot')
    if requested and depot != requested:
        return ItemAssessment.refuse('PICKUP_DEPOT_MISMATCH')
    condition = packing_status(row['attributes'],depot,request.at)
    if condition['pending']:
        return ItemAssessment.refuse('CONTAINER_INSPECTION_INCOMPLETE')
    clock = transport_clock(scans,request.at,depot)
    quality = 1-min(.16,(clock['age_seconds']/rule.latest_delivery)*.12) if clock else 1
    return ItemAssessment(quality,{'verified_depot':depot,'latest_scan':scans[-1].ordinal,
                                   'packing':condition,'custody_clock':clock})
