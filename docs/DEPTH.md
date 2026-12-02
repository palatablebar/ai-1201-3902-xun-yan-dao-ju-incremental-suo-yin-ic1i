# 巡演道具增量索引的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 巡演道具库管理员根据跨剧场移库与撤回的巡演道具卡生成保留冻结单的在库道具检索代际。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 prop_generations | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/propreturn/prop_generations/contracts.py`  `src/propreturn/prop_generations/service.py` | `tests/test_prop_generations.py` |
| M2 stock_postings | 按变更键更新倒排项，打分使用可见集合内 BM25 统计量 | `POST /find-prop` | `src/propreturn/stock_postings/contracts.py` `src/propreturn/stock_postings/postings.py` `src/propreturn/stock_postings/service.py` | `tests/test_stock_postings.py` |
| M3 transfer_clock | 按半衰期折算观测信号，近期开场作小幅时效加成 | `POST /find-prop` | `src/propreturn/transfer_clock/contracts.py` `src/propreturn/transfer_clock/freshness.py` `src/propreturn/transfer_clock/service.py` | `tests/test_transfer_clock.py` |
| M4 recall_notices | 撤回通知有期限和修订上限，历史版本受到实时隔离单约束 | `POST /find-prop` | `src/propreturn/recall_notices/contracts.py` `src/propreturn/recall_notices/recall_rules.py` `src/propreturn/recall_notices/service.py` | `tests/test_recall_notices.py` |
| M5 shelf_order | 按分数和修订号稳定排序，翻页游标绑定代际与请求身份 | `POST /find-prop` | `src/propreturn/shelf_order/contracts.py` `src/propreturn/shelf_order/cursor.py` `src/propreturn/shelf_order/service.py` | `tests/test_shelf_order.py` |
| M6 circulation_log | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/propreturn/circulation_log/contracts.py`  `src/propreturn/circulation_log/service.py` | `tests/test_circulation_log.py` |
| M7 transfer_verification | 按完整的扫描链核验转运、到站和复检 | `POST /find-prop` | `src/propreturn/transfer_verification/contracts.py` `src/propreturn/transfer_verification/transfer_verification_rules.py` | `tests/test_transfer_verification.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/propreturn/recall_notices/service.py` | `tests/test_recall_notices.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/propreturn/prop_generations/service.py` | `tests/test_prop_generations.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/propreturn/prop_generations/service.py` | `tests/test_prop_generations.py::TestCatalog::test_commit_and_restart` |
| TRAP-42 | 未来的运营数据不能影响当前请求 | `src/propreturn/transfer_clock/service.py` | `tests/test_transfer_clock.py::TestSignal::test_future_clock_does_not_enter_decay` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/propreturn/stock_postings/service.py` | `tests/test_stock_postings.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/propreturn/transfer_clock/service.py` | `tests/test_transfer_clock.py::TestSignal::test_candidate_invariance_in_mixed_batch` `tests/test_stock_postings.py::TestRetrieval::test_delta_matches_full_snapshot` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/propreturn/stock_postings/service.py` | `tests/test_stock_postings.py::TestRetrieval::test_upstream_dictionary_replacement` |
| TRAP-57 | 复合名夹带尺寸/仓位时整串别名失效、限定词抬高门槛，长尾替补召回不到；放宽后杂项污染翻页 | `src/propreturn/stock_postings/query_plan.py` `src/propreturn/stock_postings/postings.py` | `tests/test_agent_compound_paging.py::TestCompoundRecall` |
| TRAP-58 | 空查或无有效词不得回退吐全库 | `src/propreturn/stock_postings/query_plan.py` `src/propreturn/stock_postings/postings.py` | `tests/test_agent_compound_paging.py::TestEmptyQueryStable` |
| TRAP-59 | 固定代际翻到末页须无重无漏、页校验和与整段校验和一致 | `src/propreturn/shelf_order/cursor.py` | `tests/test_agent_compound_paging.py::TestPaginationInvariants::test_full_walk_has_no_duplicate_no_missing_and_consistent_checksums` |
| TRAP-60 | 代际或追问词更新后旧游标必须立即拒翻；同一 request_id 的游标页不得误触幂等复用 | `src/propreturn/shelf_order/cursor.py` `src/propreturn/circulation_log/contracts.py` | `tests/test_agent_compound_paging.py::TestPaginationInvariants` `tests/test_agent_compound_paging.py::TestHttpPagingEntry` |

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
