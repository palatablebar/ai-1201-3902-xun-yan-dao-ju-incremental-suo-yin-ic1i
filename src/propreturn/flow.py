from dataclasses import asdict, replace
from pathlib import Path

from .model import Candidate, Conflict, Missing, Request, identifier, integer, mapping
from .prop_generations.service import Catalog
from .stock_postings.service import compile_index, inspect_query, validate_policy as check_search
from .transfer_clock.service import distribution, epoch_horizon, validate as check_signal
from .recall_notices.service import available, eligible_revision, validate as check_rules
from .shelf_order.service import choose_with_metrics, validate as check_ranking
from .circulation_log.contracts import RunKey, rolling_funnel
from .circulation_log.service import Receipts
from .transfer_verification.service import assess, validate as check_operation


def prepare(records, options, before, changes):
    for verify in (check_rules,check_signal,check_ranking,check_operation,check_search):
        verify(options)
    return compile_index(records,options,before,changes)


def evaluate(envelope, query, recorder):
    admitted, restrictions = available(envelope,query)
    visibility = replace(envelope,rows=admitted)
    matches, retrieval = inspect_query(visibility,query)
    window = epoch_horizon(envelope,query.at)
    telemetry = recorder.observations(envelope.epoch,window['first_observation'],window['before'])
    cohort, hits, bands = distribution(envelope,query,matches,telemetry)
    candidates, warnings = assess(visibility,query,hits,cohort)
    combined = restrictions | {code:warnings[code]+restrictions.get(code,0) for code in warnings}
    response = choose_with_metrics(envelope,query,cohort,candidates)
    return response | {'filtered':combined,'signals':asdict(bands),'recalled':retrieval['methods'] and len(matches) or 0,
                       'observation_window':window,'search':retrieval,'route':cohort.lane,'experiment':cohort.experiment,'bucket':cohort.bucket,
                       'digest':envelope.digest,'at':query.at,'route_reason':cohort.reason}


def health(snapshot):
    return dict(status='ok',epoch=snapshot.epoch,version=snapshot.version,digest=snapshot.digest)


class Desk:
    def __init__(self, residence):
        parent = Path(residence)
        self.catalog = Catalog(parent.joinpath('register.sqlite3'),prepare)
        self.receipts = Receipts(parent.joinpath('receipt_book.sqlite3'))

    def status(self):
        return health(self.catalog.read())

    def activity(self):
        loaded = self.catalog.read()
        report = self.catalog.release_info(loaded.version)
        return dict(head=health(loaded),history=self.catalog.history(),generation=report,
                    observations=self.receipts.summary(loaded.epoch),recent=self.receipts.timeline(loaded.epoch,0,20))

    def find(self, incoming):
        lookup = Request.parse(incoming)
        for attempt in range(3):
            loaded = self.catalog.read()
            nonce = RunKey.build(lookup,loaded)
            replay = self.receipts.replay(nonce)
            if replay is None:
                verdict = evaluate(loaded,lookup,self.receipts)
                if self.catalog.read().epoch != loaded.epoch:
                    continue
                replay = self.receipts.save(nonce,verdict['route'],verdict)
            if self.catalog.read().epoch == nonce.epoch:
                return replay
        raise Conflict('CATALOG_MOVED_DURING_REQUEST')

    def funnel(self, request):
        latest = self.catalog.read()
        timestamp = integer(request.get('at'),'report cutoff')
        active = integer(request.get('epoch',latest.epoch),'activation')
        return {'epoch':active,'at':timestamp,'windows':rolling_funnel(self.receipts,active,timestamp)}

    def citation(self, incoming):
        data = mapping(incoming,'citation')
        query = Request.parse(dict(data,query=''))
        generation = self.catalog.read()
        expected = integer(data.get('version'),'generation',1)
        if generation.version != expected:
            raise Conflict('CITATION_GENERATION_EXPIRED')
        key = identifier(data.get('document'),'document')
        revision = integer(data.get('revision'),'revision',1)
        source = eligible_revision(generation,query,key,revision)
        if source is None:
            raise Missing('NO_CURRENT_CITATION')
        confirmed, _ = assess(generation,query,[Candidate(key,source,1)],None)
        if not confirmed:
            raise Missing('NO_CURRENT_CITATION')
        doc = source['body']
        left = integer(data.get('start'),'span start',0,len(doc))
        right = integer(data.get('end'),'span end',left+1,len(doc))
        if self.catalog.read().epoch != generation.epoch:
            raise Conflict('CATALOG_MOVED_DURING_REQUEST')
        return dict(document=key,revision=revision,version=expected,quote=doc[left:right])
