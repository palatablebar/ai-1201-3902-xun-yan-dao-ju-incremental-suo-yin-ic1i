"""复合道具名检索与代际翻页回归。

覆盖任务要求：
- 夹带尺寸/仓位的复合道具名经片段别名 + 角色化匹配召回长尾替补，
  只撞碎片/限定词的杂项不进入候选；
- 追问词（follow_up）被吸纳参与排序，但不能单独引入无核心身份的候选；
- 空查或无有效词稳定返回空结果，绝不吐全库；
- 固定代际沿现有 /find-prop 游标翻到末页：无重、无漏、序号连续、
  页校验和可复算且整段 collection_checksum 跨页一致；
- 游标绑定代际与追问词（及查询）身份，更新后旧游标立刻以
  CURSOR_SCOPE_CHANGED 拒翻（含 Desk 与 HTTP 入口）。
"""

import json
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request as Call, urlopen

from propreturn.flow import Desk
from propreturn.http_api import Server
from propreturn.model import Conflict, ContractError, Request
from propreturn.shelf_order.contracts import DisplayPolicy, canonical_order, surviving
from propreturn.shelf_order.cursor import configure, request_anchor, verify_page
from propreturn.shelf_order.service import choose_with_metrics
from propreturn.stock_postings.service import inspect_query, retrieve
from propreturn.transfer_clock.contracts import Cohort


def prop(key, title, *, revision=1, group='crate', tags=None, clock=None,
         roles=None, facets=None, blocked_attrs=None):
    attributes = {'disposition': 'released', 'clearance_revision': revision}
    if clock is not None:
        attributes['clock'] = clock
    if blocked_attrs:
        attributes.update(blocked_attrs)
    return {
        'key': key, 'revision': revision, 'title': title,
        'body': f'{title}。剧场调度记录，交接前按扫描链清点。',
        'region': 'central', 'group': group, 'roles': roles or [],
        'tags': tags or [title, '舞台构件'], 'facets': facets or {},
        'starts': 10000, 'ends': 30000, 'attributes': attributes,
    }


FAMILY = [
    prop('main-big', '红木箱大号三号仓位',
         tags=['红木箱', '大号', '三号仓位'], facets={'slot': 'C-03'},
         clock={'observed_at': 11990, 'value': 0.95, 'slot_at': 12400}),
    prop('alt-mid', '红木箱中号二号仓位',
         tags=['红木箱', '中号', '二号仓位'], facets={'slot': 'C-02'},
         clock={'observed_at': 10390, 'value': 0.74, 'slot_at': 15600}),
    prop('alt-small', '红木箱小号一号架',
         tags=['红木箱', '小号', '一号架'], facets={'slot': 'A-01'},
         clock={'observed_at': 9590, 'value': 0.66, 'slot_at': 17200}),
    prop('alt-wide', '红木箱加宽五号位', revision=2,
         tags=['红木箱', '加宽', '五号位'], facets={'slot': 'E-05'},
         clock={'observed_at': 11000, 'value': 0.8, 'slot_at': 14000}),
    prop('alt-huge', '红木箱特大号七号库',
         tags=['红木箱', '特大号', '七号库'], facets={'slot': 'G-07'},
         clock={'observed_at': 11800, 'value': 0.9, 'slot_at': 12500}),
]
JUNK = [
    prop('junk-color', '红木色绒布背景', group='cloth',
         tags=['红木色', '绒布', '背景']),
    prop('junk-light', '八孔灯架可借', group='light',
         tags=['八孔灯架可借', '舞台构件']),
    prop('misc-iron', '铁木箱大号五号位', group='crate',
         tags=['铁木箱', '大号', '五号位']),
]

COMPOUND_REGISTRY = {
    'expected_epoch': 0,
    'operator': 'night-desk',
    'records': FAMILY + JUNK,
    'policy': {
        'aliases': {'红木箱子': '红木箱', '便携月台': '折叠月台'},
        'selection': {'floor': 0.08, 'request_cap': 30},
        'search': {'core_coverage': 0.5},
    },
}

FAMILY_KEYS = [row['key'] for row in FAMILY]
JUNK_KEYS = [row['key'] for row in JUNK]


class CompoundBase(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.home = Path(self.scratch.name)
        self.desk = Desk(self.home)
        self.publish = self.desk.catalog.promote(COMPOUND_REGISTRY)
        self.snapshot = self.desk.catalog.read()

    def request(self, **overrides):
        body = {'query': '红木箱子大号三号仓位', 'at': 12000, 'limit': 30}
        body.update(overrides)
        return Request.parse(body)

    def layer_page(self, snapshot, request):
        return choose_with_metrics(snapshot, request, Cohort(), retrieve(snapshot, request))

    def walk_layer(self, snapshot, request, limit=None):
        first = replace(request, limit=limit or request.limit) if limit else request
        pages, keys = [], []
        current = first
        while True:
            page = self.layer_page(snapshot, current)
            anchor = request_anchor(snapshot, current)
            self.assertTrue(verify_page(page, anchor), 'page checksum must verify')
            pages.append(page)
            keys.extend(item['key'] for item in page['items'])
            if page['next_cursor'] is None:
                break
            current = replace(first, cursor=page['next_cursor'])
        return pages, keys


class TestCompoundRecall(CompoundBase):
    def test_compound_alias_recalls_all_substitutes_without_junk(self):
        request = self.request()
        hits = retrieve(self.snapshot, request)
        hit_keys = {hit.key for hit in hits}
        for key in FAMILY_KEYS:
            self.assertIn(key, hit_keys, f'长尾替补 {key} 必须被复合查询召回')
        for key in JUNK_KEYS:
            self.assertNotIn(key, hit_keys, f'杂项 {key} 不得进入候选')
        plan = inspect_query(self.snapshot, request)[1]['query_plan']
        self.assertTrue(plan['valid'])
        self.assertEqual(plan['reason'], 'COMPOUND_PLAN')
        self.assertEqual(plan['core_terms'], ['红木', '木箱'])
        self.assertIn('大号', plan['qualifier_terms'])
        self.assertIn('仓位', plan['qualifier_terms'])

    def test_alias_span_works_without_exact_whole_string_match(self):
        # 旧实现只对整串做别名查找，“红木箱子大号三号仓位”整串无法命中别名。
        for query in ('红木箱子大号三号仓位', '红木箱大号三号仓位'):
            keys = {hit.key for hit in retrieve(self.snapshot, self.request(query=query))}
            self.assertEqual(set(FAMILY_KEYS), keys)
            self.assertFalse(keys & set(JUNK_KEYS))

    def test_primary_held_then_pagination_still_finds_substitutes(self):
        epoch = self.snapshot.epoch
        self.desk.catalog.hold({'expected_epoch': epoch, 'key': 'main-big',
                                'revision': 1, 'blocked': True,
                                'reason': '主选被刷掉', 'operator': 'night-desk'})
        snapshot = self.desk.catalog.read()
        response = self.desk.find({'query': '红木箱子大号三号仓位', 'at': 12000,
                                   'limit': 2, 'request_id': 'substitute-walk'})
        self.assertNotIn('main-big', [item['key'] for item in response['items']])
        # 与 flow.evaluate 一致：实时冻结/可见性在召回前排除被冻结条目。
        from propreturn.recall_notices.service import available
        admitted, _ = available(snapshot, self.request(query='红木箱子大号三号仓位'))
        visible = replace(snapshot, rows=admitted)
        pages, keys = self.walk_layer(visible, self.request(query='红木箱子大号三号仓位'), limit=2)
        self.assertNotIn('main-big', keys)
        self.assertEqual(set(keys), set(FAMILY_KEYS) - {'main-big'})
        self.assertGreater(len(pages), 1, 'limit=2 时应产生多页供翻页找替补')

    def test_follow_up_qualifiers_rerank_matching_slot(self):
        base = self.request(query='红木箱', follow_up='')
        asked = self.request(query='红木箱', follow_up='二号仓位')
        base_scores = {c.key: c.relevance for c in retrieve(self.snapshot, base)}
        asked_hits = retrieve(self.snapshot, asked)
        asked_scores = {c.key: c.relevance for c in asked_hits}
        plan = inspect_query(self.snapshot, asked)[1]['query_plan']
        self.assertIn('二号', plan['qualifier_terms'])
        # 追问中的仓位词让二号仓位替补获得额外相关性，排名前移。
        self.assertGreater(asked_scores['alt-mid'], base_scores['alt-mid'])
        ranked = self.layer_page(self.snapshot, asked)
        self.assertEqual(ranked['items'][0]['key'], 'alt-mid')

    def test_follow_up_chit_chat_does_not_add_candidates(self):
        request = self.request(query='红木箱', follow_up='有没有别的替补，谢谢')
        keys = {hit.key for hit in retrieve(self.snapshot, request)}
        self.assertEqual(keys, set(FAMILY_KEYS))
        plan = inspect_query(self.snapshot, request)[1]['query_plan']
        self.assertEqual(plan['follow_terms'], ['替补'])

    def test_follow_up_absorption_can_be_disabled(self):
        registry = json.loads(json.dumps(COMPOUND_REGISTRY))
        registry['expected_epoch'] = self.publish['epoch']
        registry['policy']['search'] = {'absorb_follow_up': False}
        self.desk.catalog.promote(registry)
        snapshot = self.desk.catalog.read()
        plan = inspect_query(snapshot, self.request(query='红木箱', follow_up='二号仓位'))[1]['query_plan']
        self.assertEqual(plan['follow_terms'], [])
        self.assertNotIn('二号', plan['qualifier_terms'])

    def test_invalid_search_policy_is_rejected_at_publish(self):
        for bad in ({'core_coverage': 2}, {'core_coverage': -0.5},
                   {'absorb_follow_up': 'yes'}):
            registry = json.loads(json.dumps(COMPOUND_REGISTRY))
            registry['expected_epoch'] = self.publish['epoch']
            registry['policy']['search'] = bad
            with self.assertRaises((ContractError, ValueError)):
                self.desk.catalog.promote(registry)


class TestEmptyQueryStable(CompoundBase):
    EMPTY_QUERIES = ('', '   ', '\t\n', '???', '。。。', '——',
                     '你好请问一下', '大号三号仓位', '3米', '三号仓位')

    def test_empty_or_invalid_words_return_empty_without_full_library(self):
        self.assertGreater(len(self.snapshot.rows), 0)
        for query in self.EMPTY_QUERIES:
            with self.subTest(query=query):
                self.assertEqual(retrieve(self.snapshot, self.request(query=query)), [])
                response = self.desk.find({'query': query, 'at': 12000})
                self.assertEqual(response['items'], [])
                self.assertEqual(response['status'], 'no_match')
                self.assertEqual(response['available'], 0)
                self.assertEqual(response['page_state'], 'empty_query')
                self.assertEqual(response['recalled'], 0)

    def test_empty_query_does_not_emit_cursor(self):
        response = self.layer_page(self.snapshot, self.request(query='???'))
        self.assertIsNone(response['next_cursor'])
        self.assertEqual(response['integrity']['checksum'], None)


class TestPaginationInvariants(CompoundBase):
    def _oracle(self, request):
        hits = retrieve(self.snapshot, request)
        plan = DisplayPolicy.load(self.snapshot.policy)
        eligible = surviving(hits, plan)
        rule = configure(DisplayPolicy.load(self.snapshot.policy))
        return [hit.key for hit in canonical_order(eligible)[:rule.max_depth]]

    def test_full_walk_has_no_duplicate_no_missing_and_consistent_checksums(self):
        request = self.request(query='红木箱子', limit=2)
        expected = self._oracle(request)
        self.assertEqual(set(expected), set(FAMILY_KEYS))  # 别名整串路径下五个同族条目
        self.assertFalse(set(expected) & set(JUNK_KEYS))
        pages, keys = self.walk_layer(self.snapshot, request)
        self.assertEqual(keys, expected)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual([item['ordinal'] for page in pages for item in page['items']],
                         list(range(1, len(keys) + 1)))
        self.assertTrue(all(page['end_reached'] or page['next_cursor'] for page in pages[:-1]))
        self.assertTrue(pages[-1]['end_reached'])
        self.assertIsNone(pages[-1]['next_cursor'])
        seals = {page['integrity']['collection_checksum'] for page in pages}
        self.assertEqual(len(seals), 1, '整段校验和必须跨页一致')

        # 再走一遍，每页页校验和必须逐页相同（确定性）。
        again_pages, again_keys = self.walk_layer(self.snapshot, request)
        self.assertEqual(again_keys, keys)
        self.assertEqual([p['integrity']['checksum'] for p in again_pages],
                         [p['integrity']['checksum'] for p in pages])

    def test_cursor_rejects_follow_up_change(self):
        request = self.request(query='红木箱子', limit=2)
        first = self.layer_page(self.snapshot, request)
        self.assertIsNotNone(first['next_cursor'])
        changed = replace(request, cursor=first['next_cursor'], follow_up='二号仓位')
        with self.assertRaisesRegex(Conflict, 'CURSOR_SCOPE_CHANGED'):
            self.layer_page(self.snapshot, changed)

    def test_cursor_rejects_query_change(self):
        request = self.request(query='红木箱子', limit=2)
        first = self.layer_page(self.snapshot, request)
        changed = replace(request, cursor=first['next_cursor'], query='红木箱')
        with self.assertRaisesRegex(Conflict, 'CURSOR_SCOPE_CHANGED'):
            self.layer_page(self.snapshot, changed)

    def test_cursor_rejects_generation_change(self):
        request = self.request(query='红木箱子', limit=2)
        first = self.layer_page(self.snapshot, request)
        moved = replace(self.snapshot, epoch=self.snapshot.epoch + 1)
        follow = replace(request, cursor=first['next_cursor'])
        with self.assertRaisesRegex(Conflict, 'CURSOR_SCOPE_CHANGED'):
            self.layer_page(moved, follow)

    def test_desk_walk_with_shared_request_id_and_stale_rejection(self):
        payload = {'query': '红木箱子', 'at': 12000, 'limit': 2, 'request_id': 'shared-page'}
        oracle = self.desk.find(dict(payload, limit=30, request_id='shared-oracle'))
        expected = [item['key'] for item in oracle['items']]
        self.assertEqual(set(expected), set(FAMILY_KEYS))

        body = dict(payload)
        keys, pages = [], []
        while True:
            page = self.desk.find(body)
            pages.append(page)
            keys.extend(item['key'] for item in page['items'])
            if page['next_cursor'] is None:
                break
            body = dict(payload, cursor=page['next_cursor'])
        self.assertEqual(keys, expected)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertGreater(len(pages), 1)
        first_cursor = pages[0]['next_cursor']

        with self.assertRaisesRegex(Conflict, 'CURSOR_SCOPE_CHANGED'):
            self.desk.find(dict(payload, cursor=first_cursor, follow_up='追问更新'))

        epoch = self.desk.catalog.read().epoch
        self.desk.catalog.hold({'expected_epoch': epoch, 'key': 'alt-mid',
                                'revision': 1, 'blocked': True,
                                'reason': '代际推进', 'operator': 'night-desk'})
        with self.assertRaisesRegex(Conflict, 'CURSOR_SCOPE_CHANGED'):
            self.desk.find(dict(payload, cursor=first_cursor))


class TestHttpPagingEntry(CompoundBase):
    def test_http_walk_and_stale_cursor_returns_409(self):
        with Server(('127.0.0.1', 0), self.home) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'

                def call(path, payload=None):
                    data = json.dumps(payload).encode() if payload is not None else None
                    req = Call(base + path, data=data, headers={'Content-Type': 'application/json'})
                    try:
                        with urlopen(req, timeout=3) as res:
                            return res.status, json.load(res)
                    except HTTPError as error:
                        return error.code, json.load(error)

                status, empty = call('/find-prop', {'query': '???', 'at': 12000})
                self.assertEqual(status, 200)
                self.assertEqual(empty['items'], [])
                self.assertEqual(empty['available'], 0)

                payload = {'query': '红木箱子', 'at': 12000, 'limit': 2, 'request_id': 'http-walk'}
                status, oracle = call('/find-prop', dict(payload, limit=30, request_id='http-oracle'))
                self.assertEqual(status, 200)
                expected = [item['key'] for item in oracle['items']]

                body = dict(payload)
                keys = []
                first_cursor = None
                while True:
                    status, page = call('/find-prop', body)
                    self.assertEqual(status, 200)
                    keys.extend(item['key'] for item in page['items'])
                    if first_cursor is None:
                        first_cursor = page['next_cursor']
                    if not page['next_cursor']:
                        break
                    body = dict(payload, cursor=page['next_cursor'])
                self.assertEqual(keys, expected)
                self.assertEqual(len(keys), len(set(keys)))
                self.assertIsNotNone(first_cursor)

                status, rejected = call('/find-prop',
                                        dict(payload, cursor=first_cursor, follow_up='新追问'))
                self.assertEqual(status, 409)
                self.assertEqual(rejected['error'], 'CURSOR_SCOPE_CHANGED')
            finally:
                server.shutdown()
                runner.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
