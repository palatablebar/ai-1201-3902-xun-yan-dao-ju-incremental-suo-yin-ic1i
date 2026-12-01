from dataclasses import dataclass
from math import exp2

from ..model import integer, number
from .contracts import Cohort, observation_value


@dataclass(frozen=True)
class Freshness:
    half_life: int
    minimum: float
    new_weight: float
    anticipation: int

    def decay(self, age):
        return self.minimum + (self.new_weight - self.minimum) * exp2(-age/self.half_life)


def configure(policy):
    source = policy.source
    minimum = number(source.get('minimum_weight', .23), 'minimum_weight', .05, 1)
    return Freshness(integer(source.get('half_life', 7200), 'half_life', 1, 604800),
                     minimum, number(source.get('new_weight', 1.15), 'new_weight', minimum, 2),
                     integer(source.get('lookahead', 14400), 'lookahead', 0, 604800))


def pick_route(request, observations, limits):
    return Cohort()


def latest_authorized(value, request):
    if not isinstance(value,list):
        return value
    eligible = []
    for item in value:
        if not isinstance(item,dict):
            continue
        when = item.get('observed_at')
        priority = item.get('priority',0)
        if type(when) is int and when<=request.at and type(priority) is int:
            eligible.append((when,priority,item))
    if not eligible:
        return None
    best_time, highest,_ = max(eligible,key=lambda sample:sample[:2])
    top = [sample for when,priority,sample in eligible if (when,priority)==(best_time,highest)]
    return top[0] if all(sample==top[0] for sample in top) else None


def weight(row, request, cohort, policy, limits):
    attributes = row['attributes']
    stamp = latest_authorized(attributes.get('clock'),request)
    strength, problem = observation_value(stamp, at=request.at, history=policy.history)
    if strength is None:
        return policy.baseline, problem
    age = request.at - stamp['observed_at']
    freshness = limits.decay(age)
    planning_time = stamp.get('slot_at')
    if planning_time is not None:
        if type(planning_time) is not int:
            return policy.baseline, 'BAD_CALENDAR_SLOT'
        until = planning_time - request.at
        if until < 0:
            return limits.minimum*strength, 'SLOT_ALREADY_STARTED'
        if limits.anticipation and until < limits.anticipation:
            urgency = (limits.anticipation - until) / limits.anticipation
            freshness = min(limits.new_weight, freshness*(1 + .25*urgency))
    reliability = .5 + strength*.5
    return freshness * reliability, 'TIME_DECAY'


def estimate_many(rows, request, policy):
    limits = configure(policy)
    return {r['key']: weight(r, request, Cohort(), policy, limits) for r in rows}
