from .contracts import SearchPolicy, term_evidence
from .postings import build, query
from .query_plan import QueryConfig, build_query_plan


def validate_policy(policy):
    return QueryConfig.load(policy)


def compile_index(rows, rules, previous, changed):
    policy = SearchPolicy.load(rules)
    return build(rows, policy, previous, changed)


def retrieve(snapshot, request):
    if not snapshot.rows:
        return []
    return query(snapshot.index, snapshot.rows, request, snapshot.policy)


def inspect_query(snapshot, request):
    results = retrieve(snapshot, request)
    plan = build_query_plan(request, snapshot.index, snapshot.policy)
    return results, {'methods': term_evidence(results), 'catalog_generation': snapshot.version,
                     'query_plan': plan.describe(), **candidate_groups(results)}


def candidate_groups(results):
    counters = {}
    for entry in results:
        category = entry.row['group']
        if category not in counters:
            counters[category] = 0
        counters[category] += 1
    return {'match_groups':len(counters),'largest_match_group':max(counters.values(),default=0),
            'multiple_match_groups':sum(count>1 for count in counters.values())}
