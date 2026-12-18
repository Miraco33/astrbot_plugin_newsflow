"""Checks for the facts used to compare and summarize reports."""

import re
from decimal import Decimal

from ..editorial import source_fields, policy_stage

_SCALES = {
    "万": 10**4,
    "亿": 10**8,
    "万亿": 10**12,
    "million": 10**6,
    "mn": 10**6,
    "billion": 10**9,
    "bn": 10**9,
    "trillion": 10**12,
    "tn": 10**12,
}
_UNITS = {
    "人民币": "CNY",
    "元": "CNY",
    "yuan": "CNY",
    "人民币元": "CNY",
    "美元": "USD",
    "$": "USD",
    "欧元": "EUR",
    "€": "EUR",
    "英镑": "GBP",
    "£": "GBP",
    "港元": "HKD",
    "日元": "JPY",
    "percent": "%",
    "per cent": "%",
    "％": "%",
    "个百分点": "pp",
    "percentage points": "pp",
    "基点": "bp",
    "个基点": "bp",
    "bps": "bp",
    "basis points": "bp",
}
_VALUE = re.compile(
    r"(?P<prefix>HK\$|US\$|[$€£]|人民币)?\s*"
    r"(?P<num>\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<scale>万亿|万|亿|million\b|billion\b|trillion\b|mn\b|bn\b|tn\b)?\s*"
    r"(?P<unit>人民币元|人民币|美元|欧元|英镑|港元|日元|元|yuan\b|%|％|个百分点|"
    r"percentage[ -]points?\b|per ?cent\b|个基点|基点|bps?\b|basis[ -]points?\b)?",
    re.I,
)


_POINT_MOVE = re.compile(
    r"\b(?P<size>three[ -]quarters?|quarter|half)"
    r"(?:[ -]of)?(?:[ -]a)?[ -](?P<pct>percentage[ -])?points?\b",
    re.I,
)
_RATE_CONTEXT = re.compile(
    r"\b(?:interest[ -]rates?|rates?|central bank|fed|ecb|boe|boj|pboc|rba)\b", re.I
)


def quantities(text):
    # A movement in percentage points is not a percentage level.
    values = set()
    for move in _POINT_MOVE.finditer(text):
        if not move["pct"] and not _RATE_CONTEXT.search(text):
            continue
        size = move["size"].lower()
        bps = 75 if size.startswith("three") else 50 if size == "half" else 25
        values.add(("bp", Decimal(bps)))
    for match in _VALUE.finditer(text):
        prefix, num, scale, unit = match.groups()
        if not (unit or prefix):
            continue
        code = (unit or prefix).lower().replace("-", " ")
        code = {
            "us$": "$",
            "hk$": "港元",
            "basis point": "bp",
            "percentage point": "pp",
        }.get(code, code)
        number = Decimal(num.replace(",", "")) * _SCALES.get((scale or "").lower(), 1)
        code = _UNITS.get(code, code)
        values.add(("bp", number * 100) if code == "pp" else (code, number))
    return values


def missing_qualification(news, summary):
    if not summary or not re.search(r"[\u4e00-\u9fff]", summary):
        return False
    title, _ = source_fields(news)
    if policy_stage(news) == "政策动向" and not re.search(
        r"正研究|在研究|酝酿|考虑|拟|草案|计划|或将|可能|讨论|征求意见|尚未|据悉|传出|消息人士|知情人士|准备|提议|将",
        summary,
    ):
        return True
    return bool(
        re.search(r"\bup to\b|最高可达|至多", title, re.I)
        and quantities(summary)
        and not re.search(r"最高|至多|多达|上限|不超过", summary)
    )


def ungrounded_quantity(news, summary):
    """Only accept amounts and rates traceable to this report, not its neighbors."""
    claims = quantities(summary)
    if not claims:
        return False
    text = " ".join(source_fields(news))
    return not claims.issubset(quantities(text))


def _subject(title):
    match = re.match(r"^([^:：，。]{2,25})[:：]", title)
    if not match:
        match = re.match(
            r"^([A-Z][A-Za-z0-9. &-]{1,24}?)\s+(?i:reports?|posts?|announces?|raises?|cuts?|expands?)\b"
            r"|^([\u4e00-\u9fffA-Za-z0-9]{2,14}?)(?=发布|上半年|下半年|第[一二三四]季度|预计|宣布|拟投资|拟回购|净利|营收)",
            title,
        )
    if not match:
        return ""
    subject = next(g for g in match.groups() if g).casefold().strip()
    if re.search(
        r"快讯|消息|独家|特稿|财联社|报道|breaking|exclusive|analysis|update", subject
    ):
        return ""
    return subject


_PERIOD = re.compile(r"\bq([1-4])\b|第?([一二三四1234])季度|(上半年|下半年)", re.I)


def _periods(title):
    return {
        (m[1] or m[2] or m[3]).translate(str.maketrans("一二三四", "1234"))
        for m in _PERIOD.finditer(title)
    }


def reports_conflict(a, b):
    """Explicit conflicting evidence outranks title similarity or an AI event key."""
    left, right = str(a.get("title") or ""), str(b.get("title") or "")
    first, second = _subject(left), _subject(right)
    if (
        first
        and second
        and first != second
        and bool(re.search(r"[\u4e00-\u9fff]", first))
        == bool(re.search(r"[\u4e00-\u9fff]", second))
    ):
        return True
    for one, two in [
        (_periods(left), _periods(right)),
        (
            set(re.findall(r"\b20\d{2}\b|20\d{2}(?=年)", left)),
            set(re.findall(r"\b20\d{2}\b|20\d{2}(?=年)", right)),
        ),
    ]:
        if one and two and one.isdisjoint(two):
            return True
    for positive, negative in [
        (
            r"拟议|酝酿|征求意见|正在考虑|\b(?:proposes?|proposed|weighs?|considering|draft|mulls?)\b",
            r"正式通过|正式实施|正式生效|已获批|\b(?:enacted|takes effect|signed into law)\b",
        ),
        (
            r"上涨|加息|上调|增持|增长|上升|\b(?:hikes?|raises?|rises?|increases?)\b",
            r"下跌|降息|下调|减持|下降|下滑|\b(?:cuts?|lowers?|falls?|declines?)\b",
        ),
        (
            r"获批|批准|通过|\bapprov(?:al|ed|es)\b",
            r"否决|驳回|拒绝|\breject(?:ion|ed|s)\b",
        ),
    ]:

        def side(t):
            return int(bool(re.search(positive, t, re.I))) - int(
                bool(re.search(negative, t, re.I))
            )

        if side(left) * side(right) < 0:
            return True
    fine_a, fine_b = _fine(a), _fine(b)
    if fine_a and fine_b:
        if fine_a[1:3] != fine_b[1:3]:
            return True
        if fine_a[0] and fine_b[0] and fine_a[0] != fine_b[0]:
            return True
        if same_penalty(a, b, mapped=True):
            return False
    a_values, b_values = quantities(left), quantities(right)
    for unit in {u for u, _ in a_values} & {u for u, _ in b_values}:
        if not any(
            abs(n - m) <= max(n, m) * Decimal("0.01")
            for u, n in a_values
            for v, m in b_values
            if u == v == unit
        ):
            return True
    return False


_REGULATORS = {
    "eu": r"\bEU\b|European Commission|欧盟|欧委会",
    "us-sec": r"\bSEC\b|美国证交会|美国证券交易委员会",
    "cn-samr": r"\bSAMR\b|国家市场监管总局|国家市场监督管理总局",
}
_FINE_TARGET = re.compile(
    r"(?i:\bfines?\s+|对|处罚|向)([A-Z][a-zA-Z0-9.-]{2,})"
    r"|([A-Z][a-zA-Z0-9.-]{2,})(?=\s+(?i:is fined|fined|hit with)|回应|被罚|遭罚)"
)


def _fine(news):
    text = " ".join(source_fields(news))
    if not re.search(r"\bfine(?:s|d)?\b|罚款|罚金|处以", text, re.I):
        return None
    authorities = [
        k for k, pattern in _REGULATORS.items() if re.search(pattern, text, re.I)
    ]
    amounts = {(u, v) for u, v in quantities(text) if u in ("EUR", "USD", "CNY")}
    names = {first or second for first, second in _FINE_TARGET.findall(text)}
    if len(authorities) <= 1 and len(amounts) == len(names) == 1:
        return next(iter(authorities), None), names.pop(), *amounts.pop()
    return None


def same_penalty(a, b, *, mapped=False):
    """Require one common regulator, named target, currency and consistent size."""
    left, right = _fine(a), _fine(b)
    if not left or not right or left[1:3] != right[1:3]:
        return False
    if not (left[0] and left[0] == right[0]):
        if not mapped or bool(left[0]) == bool(right[0]):
            return False
    x, y = left[3], right[3]
    if x > 0 and abs(x - y) <= max(x, y) * Decimal("0.01"):
        return True
    # An explicitly approximate ceiling may be compared, never silently reattributed.
    larger = a if x > y else b
    approx = re.search(
        r"(?:almost|nearly|just under)\s*[€$£]\d|近\d+亿",
        " ".join(source_fields(larger)),
        re.I,
    )
    return bool(approx and min(x, y) >= max(x, y) * Decimal("0.95"))
