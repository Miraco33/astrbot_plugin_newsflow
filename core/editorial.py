"""Source text checks and briefing priorities shared by ingestion and selection."""

import re

POLICY_SOURCES = {"Bloomberg", "The Wall Street Journal"}

# Require the government to be acting, not just the subject of another country's policy.
_ACTOR = (
    r"\b(?:china|beijing|china['’]s (?:government|central bank|regulators?|cabinet|"
    r"securities watchdog|finance ministry|authorities|policymakers)|chinese (?:officials|"
    r"authorities|regulators|government|policymakers)|pboc|csrc|ndrc|people['’]s bank of china)\b"
)
_ACTION = (
    r"(?:(?:is|are|be|has|have|may|could|will|set to|to|moves to|poised to|reportedly|said to|expected to)\s+){0,3}"
    r"(?:weighs?|weighing|considers?|considering|mulls?|plans?|planning|drafts?|drafting|"
    r"proposes?|proposing|prepares?|preparing|readies|readying|discusses|discussing|seeks?|eyes?|"
    r"introduces?|announces?|releases?|unveils?|approves?|issues?|launches?|rolls? out|rolled out|unveiled|announced|approved|"
    r"eases?|tightens?|restricts?|loosens?|relax(?:es)?|scraps?|lifts?|expands?|extends?|"
    r"slashes?|cuts?|raises?|boosts?|curbs?|bans?)\b"
)
_MEASURE = (
    r"\b(?:rules?|tariffs?|polic(?:y|ies)|measures?|incentives?|restrictions?|subsid(?:y|ies)|"
    r"tax(?:es)?|duties|limits?|controls?|curbs?|stimulus|lev(?:y|ies)|support|bans?|"
    r"regulations?|requirements?|rates?|quotas?|reforms?|reserves?|spending|funding|"
    r"bailout|rescue|package|guidelines?|licen[cs]es?|rebates?|sanctions?|crackdown|"
    r"exports?|imports?|bond issuance|rrr|lending|price caps?|vouchers?|financing|subsidize)\b"
)
_POLICY = re.compile(
    _ACTOR
    + r"\s+"
    + _ACTION
    + r"(?:[^.;!?\n]|\.(?=\d)){0,100}?"
    + _MEASURE
    + r"|(?:中国(?:政府|国务院|央行|监管部门|财政部|商务部|证监会|发改委|工信部|人民银行)?|北京方面|国务院|人民银行)"
    r"(?:正在|考虑|计划|拟|将|或将|研究|酝酿|准备|宣布|发布|提出|批准|推出|出台|收紧|放宽|下调|上调|取消|扩大|征求)"
    r"[^。；！？\n]{0,55}(?:政策|补贴|关税|刺激|支持|限制|管制|监管|新规|税率|降准|降息|利率|方案|措施|办法|条例|禁令|配额|征求意见)",
    re.I,
)
_OPINION = re.compile(
    r"\b(?:analysts?|economists?|investors?|strategists?|traders?)\b.{0,45}\b"
    r"(?:expect|predict|hope|urge|forecast|bet|suggest|say|call for)\w*\b|"
    r"\b(?:orders?|urges?|pressures?|wants?|asks?|demands?|calls on|pushes|tells?|expects?|warns?|force[sd]?) (?:china|beijing) to\b|"
    r"^(?:opinion|commentary|why|what if)\b|(?:analyst|economist)s? (?:say|predict)|分析师(?:称|建议|预测|预计)|呼吁中国",
    re.I,
)
_PENDING = re.compile(
    r"\b(?:weigh\w*|consider\w*|mulls?|plans?|planning|draft\w*|propos\w*|"
    r"prepar\w*|readies|readying|discuss\w*|may|could|said to|reportedly|seeks?|eyes?|expected to|set to|poised to)\b|"
    r"拟|考虑|研究|酝酿|征求意见|或将|据悉|知情人士",
    re.I,
)
_INDUSTRY = re.compile(
    r"产能|订单|扩产|投产|量产|资本开支|资本支出|毛利|净利|营收|业绩|交付量|销量|"
    r"供需|库存|中标|采购|并购|收购|提价|降价|出口管制|"
    r"\b(?:capex|capital (?:spending|expenditure)|capacity|orders?(?! changes)|output|production|"
    r"shipments?|deliveries|sales|profit[s]?|revenue|earnings|margins?|inventories|"
    r"supply|demand|shortage|prices?|takeover|acquisition|merger|investment|stake|contract|export controls?)\b",
    re.I,
)
_CHANGE = re.compile(
    r"\d|增长|增加|下滑|下降|下调|上调|削减|扩大|新增|签署|获批|宣布|中标|投产|量产|启动|"
    r"\b(?:rise|fall|drop|gain|increase|cut|expand|reduce|approve|sign|agree|win|"
    r"raise|decline|slow|double|halt|plunge|climb|launch|surge|boost)\w*\b|"
    r"\b(?:rose|fell|won|higher|lower|growth|record high|record low)\b",
    re.I,
)


def source_fields(news):
    return (
        str(news.get("title_original") or news.get("title") or ""),
        str(news.get("summary_original") or news.get("summary") or ""),
    )


def policy_stage(news):
    if news.get("source") not in POLICY_SOURCES:
        return ""
    title, summary = source_fields(news)
    if _OPINION.search(title):
        return ""
    for line in (title, summary):
        if _POLICY.search(line) and not _OPINION.search(line):
            planned = _PENDING.search(title + " " + summary) or re.search(
                _ACTOR + r"\s+(?:to|will|moves to)\b", line, re.I
            )
            return "政策动向" if planned else "中国政策"
    return ""


def industry_signal(news):
    text = " ".join(source_fields(news))
    return bool(_INDUSTRY.search(text) and _CHANGE.search(text))


def priority(news):
    """Priority must survive translation, deduplication and rendering."""
    return (
        bool(policy_stage(news)),
        bool(industry_signal(news)),
    )


_WALL = re.compile(
    r"access denied|are you a robot|unusual activity|captcha|just a moment|"
    r"(?:verify|confirm) (?:that )?you(?:['’]re| are) (?:a )?human|"
    r"please (?:log in|sign in|subscribe)|(?:log in|sign in) or (?:register|subscribe)|"
    r"enable (?:js|javascript|cookies)|disable (?:your )?ad blocker|"
    r"(?:log in|sign in|register|subscribe|sign up) (?:now )?to (?:read|continue|access|unlock)|"
    r"already a subscriber|subscribers?[- ]only|subscription required|browser verification|"
    r"checking your browser|无权访问|"
    r"\byou(?:'ve|’ve| have) reached your (?:\w+ ){0,2}(?:article|reading) limit\b|"
    r"\bthis (?:story|article) is (?:only )?for (?:members|subscribers)\b|"
    r"\bstart your free trial (?:for|to)\b|"
    r"请先登录|订阅后|访问受限|人机验证",
    re.I,
)


def unusable_preview(source, title, summary):
    """Apply the same exclusion to new entries and cached candidates."""
    if any(
        re.fullmatch(r"(?:sign in|log in|subscribe)[.!]?", str(v or "").strip(), re.I)
        for v in (title, summary)
    ):
        return True
    if _WALL.search(f"{title} {summary}"):
        return True
    return source == "The Wall Street Journal" and bool(
        re.search(r"\bRoundup:\s*Market Talk\b", title or "", re.I)
        or re.match(r"^\s*(?:Plus,\s|Find insights? on\b)", summary or "", re.I)
    )


def excluded_keyword(source, title, summary):
    text = f"{title} {summary}".lower()
    return any(
        re.search(rf"\b{re.escape(word.lower())}", text)
        for word in source.get("exclude_keywords", [])
    )
