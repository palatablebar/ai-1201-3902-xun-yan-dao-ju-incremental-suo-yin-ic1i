from dataclasses import replace

from propreturn.transfer_clock.service import distribution
from propreturn.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSignal(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.query = Request.parse(QUERY)
        self.hit = Candidate('first', record(SAMPLE), 1.0)

    def decision(self, row=None, request=None, stats=None):
        item = self.hit if row is None else replace(self.hit, row=record(row))
        return distribution(self.snapshot, request or self.query, [item], stats or {})

    def test_provenance_count_is_exact(self):
        _, results, info = self.decision()
        self.assertEqual(info.count, 1)
        self.assertEqual(sum(info.origins.values()), 1)
        self.assertEqual(info.mass, round(results[0].signal, 7))

    def test_empty_pool_keeps_finite_mass(self):
        _, entries, summary = distribution(self.snapshot, self.query, [], {})
        self.assertEqual(entries, [])
        self.assertEqual(summary.mass, 0)
        self.assertEqual(summary.fallback, 0)

    def test_bad_signals_leave_usable_candidate(self):
        _, rows, summary = self.decision(SAMPLE | {'attributes': {}})
        self.assertGreater(rows[0].signal, 0)
        self.assertEqual(summary.count, 1)

    def test_candidate_invariance_in_mixed_batch(self):  # TRAP-53
        _, alone, _ = self.decision()
        second = replace(self.hit, key='others', relevance=0.1, row=record(SAMPLE | {'attributes': {}}))
        _, batch, _ = distribution(self.snapshot, self.query, [second, self.hit], {})
        self.assertEqual(alone[0], batch[1])

    def test_future_clock_does_not_enter_decay(self):  # TRAP-42

        before = SAMPLE | {'attributes': {'clock': {'observed_at':12001, 'value':1.0}}}
        _, rows, info = self.decision(before)
        self.assertEqual(info.origins, {'FUTURE_SIGNAL':1})
        self.assertEqual(rows[0].signal, .72)

    def test_half_life_matches_reference_formula(self):
        from propreturn.transfer_clock.freshness import Freshness
        rule = Freshness(2000, .23, 1.15, 0)
        self.assertAlmostEqual(rule.decay(2000), (.23+1.15)/2)
        self.assertGreater(rule.decay(50), rule.decay(2000))
