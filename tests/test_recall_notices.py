from dataclasses import replace

from propreturn.recall_notices.service import available, eligible_revision
from propreturn.model import Request
from tests.fixture import Base, QUERY, SAMPLE


class TestVisibility(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.request = Request.parse(QUERY)
        self.view = self.desk.catalog.read()

    def test_hidden_sibling_does_not_leave_reason(self):
        allowed, filtered = available(self.view, self.request)
        self.assertIn('first', allowed)
        self.assertNotIn('private', allowed)
        self.assertFalse(any('private' in x.lower() for x in filtered))

    def test_live_hold_denies_visible_item(self):
        self.hold(1)
        allowed, filtered = available(self.desk.catalog.read(), self.request)
        self.assertNotIn('first', allowed)
        self.assertEqual(filtered['LIVE_HOLD'], 1)

    def test_reversed_region_not_enumerable(self):
        wrong = replace(self.request, region='remote')
        self.assertEqual(available(self.view, wrong), ({}, {}))

    def test_explicit_end_is_exclusive(self):  # TRAP-23
        ends = self.view.rows['first']['ends']
        request = replace(self.request, at=ends)
        present, reasons = available(self.view, request)
        self.assertNotIn('first', present)
        self.assertGreater(reasons['OUTSIDE_VALIDITY'], 0)

    def test_revision_check_must_agree_with_current_row(self):
        self.assertIsNone(eligible_revision(self.view, self.request, 'first', 2))
        self.assertEqual(eligible_revision(self.view, self.request, 'first', 1)['key'], 'first')

    def test_expiring_recall_after_clearance(self):
        notice = {'key':'first','through':1,'window':[11000,12001]}
        rules = {'guard':{'recalls':[notice]}}
        data = replace(self.view, policy=rules)
        self.assertNotIn('first', available(data, self.request)[0])
        self.assertEqual(available(data, self.request)[1]['RECALL_NOTICE'], 1)
        self.assertIn('first', available(data, replace(self.request, at=12001))[0])
