"""复合道具名的查询计划。

剧场检索常把尺寸（三米、大号）与仓位（三号仓位、A 区）夹在道具名里，
追问词（``follow_up``）还会补充尺寸/仓位说法。旧路径只把**整串**查询
交给别名表，再对全部二元词套用同一个覆盖门槛：复合串里的限定词和跨段
二元词会抬高门槛，使共享核心道具名的长尾替补被刷掉；而无差别的放宽又会
让只撞上单个词的杂项进入候选、扰动翻页顺序。

本模块把一次请求解析成带角色的词表：

- ``core``      ：主查询的道具名核心词（整串别名或别名片段展开后的规范词），
                  只有核心词覆盖度达到门槛的文档才能进入候选；
- ``qualifier``：尺寸/仓位限定词，参与打分与排序但不决定准入；
- ``follow``    ：追问词中吸收的内容词，同样只参与打分，不单独建立核心身份。

空查询、纯标点、纯寒暄/限定词（没有核心词）一律得到 ``valid=False`` 的
计划，检索层据此稳定返回空列表，绝不回退成全库扫描。
"""

from dataclasses import dataclass
import math
import re
from typing import Mapping

from ..model import ContractError, mapping, number, strings
from .contracts import normalized


# 中文数字与阿拉伯数字（含小数）。
_NUMBER = r'(?:[0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十百千]+)'

# 尺寸 / 仓位限定片段。顺序即优先级：更具体的模式先占用区间，重叠区间跳过。
_QUALIFIER_PATTERNS = (
    # 尺寸：3 米 / 三米 / 1.2m / 20 厘米 / 五寸
    re.compile(rf'{_NUMBER}\s*(?:米|厘米|公分|毫米|寸|尺|英尺|英寸|m|cm|mm)(?![a-z])',
               re.IGNORECASE),
    # 编号仓位：三号仓位 / 3 号架 / 一号位 / 5 号库（尾部职位词可选）
    re.compile(rf'{_NUMBER}\s*号\s*(?:仓位|货位|架位|号位|库位|分区|区域|仓位号|架子|货架|架|位|库|区|格|层|排|舱|台)?'),
    # 数字直接贴位置词：三区 / 二排 / 3 层 / 五号架
    re.compile(rf'{_NUMBER}\s*(?:仓位|货位|架位|号位|库位|分区|区域|架子|货架|区|排|层|架|格|舱|位|库|台)'),
    # 位置名词在前：仓位 3 / 货架二号 / 摊位一
    re.compile(rf'(?:仓位|货位|架位|号位|库位|分区|区域|货架|架子|摊位|码头)\s*{_NUMBER}?\s*号?'),
    # 字母分区/编号：A 区 / B 排 / A3 / A-3
    re.compile(rf'[a-z]\s*(?:区|排|层|架|格|舱|位)\s*{_NUMBER}\s*号?', re.IGNORECASE),
    re.compile(rf'[a-z]\s*[-#]?\s*{_NUMBER}\s*号?', re.IGNORECASE),
    # 尺寸形容词
    re.compile(r'特大号?|超大号?|加大号?|加长号?|加宽号?|加厚号?|大号|中号|小号|迷你|微型|小型|大型'),
)

# 纯寒暄/语法填充片段。只删除这些无道具身份的说法；“替补/备用/道具/剧场”
# 等领域词不在表内，仍可作为有效词参与检索。
BUILTIN_FILLER = (
    '有没有别的', '有没有', '能不能', '可不可以', '行不行', '请问一下', '请问',
    '麻烦你', '麻烦', '谢谢', '你好', '您好', '师傅', '老师', '一下', '一些',
    '一点', '别的', '其他', '其它', '另外', '还有', '帮忙', '帮我', '替我',
    '我们', '你们', '他们', '她们', '这个', '那个', '这些', '那些', '现在',
    '今天', '明天', '昨天', '可以', '能够', '什么', '怎么', '怎样', '为什么',
    '哪里', '哪儿', '哪个', '哪些', '多少', '想要', '需要', '找找', '找一下',
    '搜索', '查一下', '看看', '或者', '还是', '也行', '也好', '的话',
    '的', '了', '吗', '呢', '吧', '啊', '呀', '嘛', '呗', '哦', '哈',
    '我', '你', '他', '她', '它', '们', '和', '与', '及', '或', '要',
)


def lex(value):
    """与倒排建索引一致的分词：英文/数字整词，中文按相邻二元切分。"""
    parts = re.findall(r'[a-z0-9]+|[㐀-鿿]+|[^\W\d_]+', normalized(value))
    found = []
    for part in parts:
        if re.fullmatch(r'[㐀-鿿]+', part):
            found.extend(part[i:i + 2] for i in range(len(part) - 1))
            if len(part) == 1:
                found.append(part)
        else:
            found.append(part)
    return found


def dedupe(tokens):
    return tuple(dict.fromkeys(tokens))


@dataclass(frozen=True)
class QueryConfig:
    core_coverage: float = 0.5
    absorb_follow_up: bool = True
    filler: tuple = ()

    @classmethod
    def load(cls, policy):
        settings = mapping(policy.get('search', {}), 'search') if isinstance(policy, Mapping) else {}
        coverage = number(settings.get('core_coverage', 0.5), 'core_coverage', 0.0, 1.0)
        absorb = settings.get('absorb_follow_up', True)
        if type(absorb) is not bool:
            raise ContractError('absorb_follow_up: BOOLEAN_REQUIRED')
        extra = strings(settings.get('filler', []), 'search filler', 60)
        phrases = dedupe((*BUILTIN_FILLER, *extra))
        return cls(coverage, absorb, phrases)


@dataclass(frozen=True)
class QueryPlan:
    query: str
    follow_up: str
    core: tuple
    qualifier: tuple
    follow: tuple
    terms: tuple
    core_required: int
    valid: bool
    reason: str = ''

    def describe(self):
        return {
            'valid': self.valid,
            'reason': self.reason,
            'core_terms': list(self.core),
            'qualifier_terms': list(self.qualifier),
            'follow_terms': list(self.follow),
            'terms': list(self.terms),
            'core_required': self.core_required,
        }


def remove_filler(text, phrases):
    for phrase in sorted(phrases, key=len, reverse=True):
        if phrase:
            text = text.replace(phrase, ' ')
    return text


def segment(text, aliases):
    """把文本切成 ``(片段, 种类)``，种类为 head/alias/qualifier。

    别名按最长优先、左到右非重叠地在复合串内展开；尺寸/仓位模式在剩余
    区间上识别，与别名区间重叠时让位给别名。
    """
    spans = []
    occupied = []

    def overlaps(start, end):
        return any(start < oe and os_ < end for os_, oe in occupied)

    for source in sorted(aliases or {}, key=len, reverse=True):
        source = normalized(source)
        if not source:
            continue
        start = 0
        while True:
            hit = text.find(source, start)
            if hit < 0:
                break
            end = hit + len(source)
            if not overlaps(hit, end):
                spans.append((hit, end, 'alias', aliases[source]))
                occupied.append((hit, end))
            start = hit + 1

    for pattern in _QUALIFIER_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            if end <= start or overlaps(start, end):
                continue
            spans.append((start, end, 'qualifier', match.group(0)))
            occupied.append((start, end))

    spans.sort(key=lambda item: item[0])
    segments = []
    cursor = 0
    for start, end, kind, payload in spans:
        if start > cursor:
            segments.append((text[cursor:start], 'head'))
        if kind == 'alias':
            segments.append((normalized(payload), 'alias'))
        else:
            segments.append((payload, 'qualifier'))
        cursor = max(cursor, end)
    if cursor < len(text):
        segments.append((text[cursor:], 'head'))
    return segments


def core_threshold(core_count, coverage):
    """核心词准入门槛。

    沿用历史的“至少覆盖一半”平衡；对只有 1~2 个二元词的短核心名
    （通常对应 2~3 字道具名）要求完整命中，避免只撞上一个巧合二元词的
    杂项进入候选。长核心名保留半数容差以召回措辞略有出入的替补。
    """
    if core_count <= 0:
        return 0
    ratio_need = math.ceil(core_count * coverage - 1e-9)
    short_identity = min(core_count, 2)
    return max(1, min(core_count, max(ratio_need, short_identity)))


def parse_supplement(text, config, aliases):
    """解析追问/补充文本，返回 (限定词, 内容词)。"""
    qualifier_tokens, content_tokens = [], []
    if not text or not config.absorb_follow_up:
        return (), ()
    cleaned = remove_filler(text, config.filler)
    if not cleaned.strip():
        return (), ()
    for fragment, kind in segment(cleaned, aliases):
        tokens = lex(fragment)
        if kind == 'qualifier':
            qualifier_tokens.extend(tokens)
        else:
            # 追问里的别名/自由词作为软内容词加权，不单独建立核心身份。
            content_tokens.extend(tokens)
    return dedupe(qualifier_tokens), dedupe(content_tokens)


def build_query_plan(request, index, policy=None):
    """根据请求与已发布索引生成确定性的查询计划。"""
    config = QueryConfig.load(policy)
    aliases = (index or {}).get('aliases', {}) or {}
    cap = int((index or {}).get('cap', 24) or 24)

    raw_query = normalized(getattr(request, 'query', '') or '')
    raw_follow = normalized(getattr(request, 'follow_up', '') or '')

    if not raw_query:
        return QueryPlan(raw_query, raw_follow, (), (), (), (), 0, False, 'EMPTY_QUERY')

    # 追问词在所有路径上都吸纳：限定词参与排序，内容词作为软信号。
    follow_qualifier, follow_content = parse_supplement(raw_follow, config, aliases)

    # 整串恰好是别名源时，保留历史“整串替换”的词表语义，保证既有别名
    # 契约与基础分数行为不变；追问词仍追加到有效词表参与打分。
    if raw_query in aliases:
        core = dedupe(lex(aliases[raw_query]))
        required = core_threshold(len(core), config.core_coverage)
        qualifier = follow_qualifier
        follow = follow_content
        terms = dedupe((*core, *qualifier, *follow))[:cap]
        return QueryPlan(raw_query, raw_follow, core, qualifier, follow, terms,
                         required, True, 'EXACT_ALIAS')

    cleaned = remove_filler(raw_query, config.filler)
    core_tokens, qualifier_tokens = [], []
    for fragment, kind in segment(cleaned, aliases):
        tokens = lex(fragment)
        if kind == 'qualifier':
            qualifier_tokens.extend(tokens)
        else:  # head 与 alias 片段共同构成道具核心身份
            core_tokens.extend(tokens)

    qualifier = dedupe((*qualifier_tokens, *follow_qualifier))
    follow = follow_content
    core = dedupe(core_tokens)

    if not core:
        # 纯标点 / 纯寒暄 / 只有尺寸仓位限定词：没有道具身份，稳定空结果。
        return QueryPlan(raw_query, raw_follow, (), qualifier, follow,
                         dedupe((*qualifier, *follow))[:cap], 0, False,
                         'NO_VALID_CORE_TERMS')

    required = core_threshold(len(core), config.core_coverage)
    terms = dedupe((*core, *qualifier, *follow))[:cap]
    return QueryPlan(raw_query, raw_follow, core, qualifier, follow, terms,
                     required, True, 'COMPOUND_PLAN')
