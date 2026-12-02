from base64 import urlsafe_b64decode, urlsafe_b64encode
import binascii
from dataclasses import dataclass
import json

from ..model import Conflict, ContractError, encoded, fingerprint
from .contracts import canonical_order, render


@dataclass(frozen=True)
class Paging:
    max_depth: int
    pageable: bool = True


def configure(rule):
    from ..model import integer
    return Paging(integer(rule.settings.get('max_depth', 500), 'page depth', 30, 3000))


def request_anchor(snapshot, request):
    return fingerprint([snapshot.version, snapshot.epoch, snapshot.digest, request.at, request.query,
                        request.actor, request.region, sorted(request.roles), request.facets, request.follow_up])


def decode(cursor, anchor):
    try:
        raw = urlsafe_b64decode(cursor.encode())
        details = json.loads(raw)
    except (ValueError, binascii.Error, UnicodeError):
        raise ContractError('MALFORMED_CURSOR') from None
    if not isinstance(details, list) or len(details) != 2 or not isinstance(details[1], str):
        raise ContractError('MALFORMED_CURSOR')
    if details[0] != anchor:
        raise Conflict('CURSOR_SCOPE_CHANGED')
    return details[1]


def encode_cursor(anchor, position):
    raw = encoded([anchor, position]).encode('utf-8')
    return urlsafe_b64encode(raw).decode('ascii')


def browse(ordered, start, count, anchor):
    finish = min(start+count,len(ordered))
    results = []
    for absolute in range(start, finish):
        reported = render(ordered[absolute])
        reported['ordinal'] = absolute+1
        results.append(reported)
    next_page = encode_cursor(anchor,ordered[finish-1].key) if finish<len(ordered) else None
    if start == 0:
        earlier = None
    elif start <= count:
        earlier = ''  # Empty cursor requests the first page.
    else:
        earlier = encode_cursor(anchor,ordered[start-count-1].key)
    return {'items':results,'next_cursor':next_page,'previous_cursor':earlier,
            'page_from':start+1 if results else None,'page_until':finish if results else None,
            'available':len(ordered)}


def checkpoints(page, anchor):
    out = []
    for item in page:
        payload = [item['key'],item['revision'],item['ordinal'],item['score']]
        out.append(fingerprint(payload))
    if not out:
        return {'checksum': None, 'first_score': None, 'last_score': None, 'tied_within_page': 0}
    scores = [hit['score'] for hit in page]
    ties = 0
    for higher, lower in zip(scores,scores[1:]):
        if higher == lower:
            ties += 1
    return {'checksum':fingerprint([anchor,out]),'first_score':scores[0],
            'last_score':scores[-1],'tied_within_page':ties}


def collection_checksum(ordered, anchor):
    """固定代际+请求身份下整条有序结果的校验和。

    每一页都携带同一个值；逐页翻完后拼接的键/修订/序号/分数必须能
    复算到它，用于证明跨页无重无漏且顺序一致。
    """
    seals = [fingerprint([hit.key, hit.row['revision'], position + 1, round(hit.score, 7)])
             for position, hit in enumerate(ordered)]
    return fingerprint([anchor, seals])


def verify_page(page, anchor):
    integrity = page.get('integrity') or {}
    return checkpoints(page['items'], anchor)['checksum'] == integrity.get('checksum')


def bound_browse(items, start, limit, stamp, count):
    fold = browse(items,start,limit,stamp)
    fold['integrity'] = checkpoints(fold['items'],stamp)
    fold['integrity']['collection_checksum'] = collection_checksum(items, stamp)
    fold['omitted_after_cap'] = max(0,count-len(items))
    if not fold['items'] and bool(count):
        fold['page_state'] = 'end_of_results'
    else:
        fold['page_state'] = 'visible' if fold['items'] else 'empty_query'
    fold['requested_count'] = limit
    fold['end_reached'] = fold['next_cursor'] is None
    fold['drawn_items'] = len(fold['items'])
    fold['presentation_cap'] = len(items)
    fold['remaining_in_generation'] = max(0,len(items)-(start+len(fold['items'])))
    return fold


def decide(snapshot, request, cohort, pool, limit, rule):
    ordered = canonical_order(pool)[:rule.max_depth]
    anchor = request_anchor(snapshot, request)
    start = 0
    if request.cursor:
        marker = decode(request.cursor, anchor)
        position = next((index for index, hit in enumerate(ordered) if hit.key == marker), None)
        if position is None:
            raise Conflict('CURSOR_POSITION_MISSING')
        start = position+1
    return bound_browse(ordered,start,limit,anchor,len(pool))
