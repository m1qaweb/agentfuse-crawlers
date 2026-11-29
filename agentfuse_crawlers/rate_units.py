"""Strict, deterministic pricing-unit and amount parsing.

A bare "$" is treated as USD when the page shows no other currency; CA$/A$/€
and named codes still block that assumption. Incomplete dimensions remain
unverified raw evidence; only explicitly scoped values produce an unapproved
Decimal string. Dates are never invented from scrape timestamps.
"""

import re
from decimal import Decimal, InvalidOperation

CURRENCY_CODES = frozenset({"USD", "EUR", "GBP", "CAD", "AUD", "JPY", "INR", "CHF"})
CURRENCY_RE = re.compile(r"(?<![A-Z])(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)(?![A-Z])", re.I)
# A bare "$" means USD unless the context shows another dollar currency.
OTHER_DOLLAR = re.compile(
    r"(?:\b(?:A|AU|C|CA|NZ|HK|S|SG|R|MX|NT)\$)|\b(?:NZD|HKD|SGD|MXN|BRL|TWD)\b", re.I)
PRICE = re.compile(
    r"(?<![\w.])(?:(USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)\s*)?"
    r"([$€£¥])?\s*(\d{1,3}(?:,\d{3})*(?:\.\d{1,8})?|\d+(?:\.\d{1,8})?)"
    r"\s*(USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)?(?![\w.])", re.I,
)
PRICE_MARKER = re.compile(r"(?:[$€£¥]\s*\d|\b(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)\s*\d)", re.I)
NON_NUMERIC = [
    ("not_available", re.compile(r"\b(?:not available|n/?a|unavailable|not offered)\b", re.I)),
    ("contact_sales", re.compile(r"\b(?:contact sales|talk to sales|contact us for pricing|request a quote)\b", re.I)),
    ("custom", re.compile(r"\b(?:custom pricing|custom quote|negotiated pricing|bespoke pricing)\b", re.I)),
    ("free", re.compile(r"^\s*(?:free|no charge|\$0(?:\.0+)?|0(?:\.0+)?)\s*$", re.I)),
    ("usage_based", re.compile(r"\b(?:pay[- ]as[- ]you[- ]go|usage.based|variable usage)\b", re.I)),
]
TEMPORAL = re.compile(
    r"\b(?:through|starting|until|before|after|effective|promo(?:tion(?:s?|al)|s?)?|"
    r"discount(?:ed)?|limited.time|expires?|first \d+ months?|trial)\b", re.I
)
CONDITIONAL = re.compile(
    r"\b(?:up to|greater than|less than|over \d|under \d|tiered|"
    r"volume(?: discount| pricing)?|varies|based on usage|from \$)\b", re.I
)
FOOTNOTE_MARK = re.compile(r"(?:\*|†|‡|\[\d+\])\s*$")

# More specific units must match before less specific ones.
UNIT_PATTERNS = [
    ("per_1m_tokens", re.compile(
        r"(?:\bper\b|/)\s*(?:(?:1\s*m(?:illion)?|one million|million)\s*"
        r"(?:input |output |cached )?tokens?|m\s*tokens?|mtok(?:ens)?)\b", re.I)),
    ("per_1k_tokens", re.compile(
        r"(?:\bper\b|/)\s*(?:1[, ]?000|1\s*k|thousand)\s*"
        r"(?:input |output )?tokens?\b", re.I)),
    ("per_token", re.compile(r"(?:\bper\b|/)\s*(?:input |output )?token\b", re.I)),
    ("per_1m_characters", re.compile(
        r"(?:\bper\b|/)\s*(?:1\s*m(?:illion)?|million)\s*characters?\b", re.I)),
    ("per_1k_requests", re.compile(
        r"(?:\bper\b|/)\s*(?:1[, ]?000|1\s*k|thousand)\s*requests?\b", re.I)),
    ("per_1k_queries", re.compile(
        r"(?:\bper\b|/)\s*(?:1[, ]?000|1\s*k|thousand)\s*quer(?:y|ies)\b", re.I)),
    ("per_query", re.compile(r"(?:\bper\b|/)\s*query\b", re.I)),
    ("per_request", re.compile(r"(?:\bper\b|/)\s*request\b", re.I)),
    ("per_image", re.compile(r"(?:\bper\b|/)\s*image\b", re.I)),
    ("per_user_month", re.compile(
        r"(?:\bper\b|/)\s*(?:user|seat)\s*(?:per|/)?\s*month\b", re.I)),
    ("per_month", re.compile(
        r"(?:\bper\b|/)\s*month\b", re.I)),
    ("per_gpu_hour", re.compile(
        r"(?:\bper\b|/)\s*(?:GPU|GPU[- ]hour)\s*(?:per|/)?\s*hour\b|/\s*GPU[- ]hour\b", re.I)),
    ("per_ocpu_hour", re.compile(
        r"(?:\bper\b|/)\s*OCPU\s*(?:per|/)?\s*hour\b", re.I)),
    ("per_vcpu_hour", re.compile(
        r"(?:\bper\b|/)\s*vCPU\s*(?:per|/)?\s*hour\b", re.I)),
    ("per_hour", re.compile(r"(?:\bper\b|/)\s*hour\b", re.I)),
    ("per_minute", re.compile(r"(?:\bper\b|/)\s*minute\b", re.I)),
]
DIMENSION_PATTERNS = [
    # Long-lived cache-write prices must not collapse into the cached-input
    # read rate or into writes with another retention commitment.
    ("cache_write_30m", re.compile(
        r"\b(?:30\s*m(?:in(?:utes?)?)?|half[- ]hour)\b\s*(?:cache\s*)?write\b"
        r"|\bcache\s*write\b.{0,30}\b30\s*m(?:in(?:utes?)?)?\b", re.I)),
    ("cache_write_12h", re.compile(
        r"\b12\s*h(?:ours?)?\b\s*(?:cache\s*)?write\b"
        r"|\bcache\s*write\b.{0,30}\b12\s*h(?:ours?)?\b", re.I)),
    ("ultrafast_input", re.compile(r"\b(?:ultra[- ]?fast|ultrafast)\b.*\binput\b", re.I)),
    ("ultrafast_output", re.compile(r"\b(?:ultra[- ]?fast|ultrafast)\b.*\boutput\b", re.I)),
    ("fast_input", re.compile(r"\bfast\b.*\binput\b", re.I)),
    ("fast_output", re.compile(r"\bfast\b.*\boutput\b", re.I)),
    ("long_context_input", re.compile(r"\b(?:long[- ]context|extended context)\b.*\binput\b", re.I)),
    ("long_context_output", re.compile(r"\b(?:long[- ]context|extended context)\b.*\boutput\b", re.I)),
    ("batch_cached_input", re.compile(r"\bbatch\b.*\bcach(?:ed|ing)?\b.*\binput\b", re.I)),
    ("batch_output", re.compile(r"\bbatch\b.*\boutput\b", re.I)),
    ("batch_input", re.compile(r"\bbatch\b.*\binput\b", re.I)),
    ("cache_write", re.compile(r"\b(?:cache (?:write|creation)|write to cache)\b", re.I)),
    ("cached_input", re.compile(r"\b(?:cached input|input cach(?:ed|ing)?|context caching)\b", re.I)),
    ("input", re.compile(r"\binput\b", re.I)),
    ("output", re.compile(r"\boutput\b", re.I)),
    ("subscription", re.compile(
        r"\b(?:seat|user)\b.*\bmonth\b|"
        r"\b(?:monthly price|plan price|monthly subscription)\b", re.I)),
    ("usage", re.compile(
        r"\b(?:unit price|usage price|request price|hourly rate|rate|"
        r"price per (?:1[, ]?000 |1k |query|request))\b", re.I)),
]
REGION_RE = re.compile(
    r"\b(?:region|location)\s*[:=]\s*"
    r"(global|worldwide|us-east-\d|us-west-\d|eu-[a-z]+-\d|"
    r"ap-[a-z]+-\d|US East|US West|EU West|EU Central|Asia Pacific)\b"
    r"|\b(?:all\s+)?(?:prices?|rates?)\s+(?:are\s+)?(?:the\s+)?"
    r"same\s+(?:in|across|for)\s+(all\s+regions)\b", re.I,
)
TIER_RE = re.compile(
    r"\b(?:tier|plan)\s*[:=, -]+\s*(free|paid|standard|priority|enterprise|"
    r"pro|business|batch|on[- ]demand|provisioned)\b"
    r"|\b(free|paid|enterprise|standard|priority|business|on[- ]demand|"
    r"provisioned)\s+tier\b"
    r"|\b(?:all\s+)?(?:prices?|rates?)\s+(?:are\s+)?(?:the\s+)?"
    r"same\s+(?:in|across|for)\s+(all\s+(?:plans|tiers))\b", re.I,
)


def clean(value, limit=500):
    return " ".join(str(value or "").split()).strip()[:limit]


def detect_unit(*scopes):
    """Reject conflicting billing denominators; prefer specialized hour units."""
    hits = set()
    for scope in scopes:
        hits.update(name for name, pattern in UNIT_PATTERNS
                    if pattern.search(clean(scope, 1500)))
    if "per_user_month" in hits:
        hits.discard("per_month")
    specialized = hits.intersection({"per_gpu_hour", "per_ocpu_hour", "per_vcpu_hour"})
    if specialized:
        # "per OCPU per hour" legitimately also matches "per hour".
        hits.discard("per_hour")
    return next(iter(hits)) if len(hits) == 1 else None


def detect_dimension(*scopes):
    for scope in scopes:
        found = [name for name, pattern in DIMENSION_PATTERNS
                 if pattern.search(clean(scope, 600))]
        if found:
            # A column with combined input/output or overlapping billing
            # modes is not a single independent rate.
            found = list(dict.fromkeys(found))
            if found[0] in {
                "cache_write_30m", "cache_write_12h",
                "ultrafast_input", "ultrafast_output", "fast_input", "fast_output",
                "long_context_input", "long_context_output", "batch_cached_input",
                "batch_input", "batch_output", "cache_write", "cached_input",
                "subscription",
            }:
                return found[0]
            if "input" in found and "output" in found:
                return None
            return found[0]
    return None


def detect_currency(raw_cell, *scopes):
    raw = clean(raw_cell, 400)
    # Conflicting currencies anywhere in this row/table context must not be
    # silently resolved by choosing the first one.
    currencies = {x.upper() for x in CURRENCY_RE.findall(raw)}
    if "€" in raw:
        currencies.add("EUR")
    if "£" in raw:
        currencies.add("GBP")
    for scope in scopes:
        currencies.update(x.upper() for x in CURRENCY_RE.findall(clean(scope, 1300)))
    return next(iter(currencies)) if len(currencies) == 1 else None


def _extract_one(pattern, scopes):
    values = _scope_values(pattern, scopes)
    return values[0] if len({x.lower() for x in values}) == 1 else None


def _scope_values(pattern, scopes):
    values = []
    for scope in scopes:
        for x in pattern.finditer(clean(scope, 350)):
            candidate = clean(
                next((group for group in x.groups() if group), ""), 80
            )
            if candidate:
                if candidate.lower() == "all regions":
                    candidate = "Global"
                elif candidate.lower() in {"all plans", "all tiers"}:
                    candidate = "All Plans"
                values.append(candidate)
    return values


def detect_region(*scopes):
    return _extract_one(REGION_RE, scopes)


def detect_tier(*scopes):
    return _extract_one(TIER_RE, scopes)


def effective_scope(obs):
    """Region and tier with the global/standard default for unstated scope."""
    region = obs.get("region") or (
        "global" if obs.get("region_applicability") == "assumed_global" else None)
    tier = obs.get("tier_or_plan") or (
        "standard" if obs.get("tier_applicability") == "assumed_standard" else None)
    return region, tier


def analyze_cell(raw_cell, *, model_label, column_header, row_header,
                 table_context, table_caption, footnotes=""):
    """Separate observable text from a safely comparable Decimal candidate."""
    raw = clean(raw_cell, 900)
    context = clean(table_context, 1200)
    heading = clean(column_header, 500)
    row_name = clean(row_header, 350)
    currency = detect_currency(raw, heading, table_caption, context)
    contextual_text = " ".join((raw, heading, row_name, table_caption, context))
    dollar_assumed = bool(
        currency is None and "$" in raw
        and not CURRENCY_RE.search(contextual_text)
        and not OTHER_DOLLAR.search(contextual_text)
    )
    if dollar_assumed:
        currency = "USD"
    # A vendor may explicitly print '/ MTok' inside the price cell itself.
    # This is a stated billing denominator, never inferred from a dollar sign.
    unit = detect_unit(raw, heading, row_name, table_caption, context)
    dimension = detect_dimension(heading, row_name)
    scopes = (heading, row_name, table_caption, context)
    region = detect_region(*scopes)
    tier = detect_tier(*scopes)
    region_conflict = region is None and bool(_scope_values(REGION_RE, scopes))
    tier_conflict = tier is None and bool(_scope_values(TIER_RE, scopes))
    model = clean(model_label, 180) or None
    reasons = []
    state = "not_displayed"
    for name, pattern in NON_NUMERIC:
        if pattern.search(raw):
            state = name
            break
    normalized = None
    observed_single_amount_decimal = None
    review_quote_amount_decimal = None
    displayed_amount = None
    amounts = list(PRICE.finditer(raw))
    negative_amount = bool(re.search(
        r"(?:^|[^\w])-\s*(?:(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)\s*)?[$€£¥]?\s*\d",
        raw, re.I,
    ))
    # If the vendor uses an unadorned number under a labeled currency column,
    # a single number is an observable candidate; do not infer missing currency.
    if state == "not_displayed" and len(amounts) == 1:
        match = amounts[0]
        amount = match.group(3)
        displayed_amount = match.group(0).strip()
        state = "numeric_candidate"
        if negative_amount:
            reasons.append("negative_or_discount_amount")
        else:
            try:
                observed_single_amount_decimal = str(
                    Decimal(amount.replace(",", ""))
                )
            except InvalidOperation:
                reasons.append("invalid_numeric_amount")
        if not currency:
            reasons.append("missing_explicit_currency")
        if not unit:
            reasons.append("missing_explicit_billing_unit")
        if not dimension:
            reasons.append("missing_price_dimension")
        if region_conflict:
            reasons.append("conflicting_region")
        if tier_conflict:
            reasons.append("conflicting_tier_or_plan")
        if not model:
            reasons.append("missing_model_or_service")
        contextual = " ".join((raw, heading, row_name, table_caption, context))
        if TEMPORAL.search(contextual):
            reasons.append("time_dependent_or_promotional_price")
        if CONDITIONAL.search(contextual):
            reasons.append("conditional_or_tiered_price")
        if FOOTNOTE_MARK.search(raw) or footnotes:
            reasons.append("unresolved_footnote")
        if observed_single_amount_decimal is not None and not reasons:
            review_quote_amount_decimal = observed_single_amount_decimal
            normalized = observed_single_amount_decimal
    elif state == "not_displayed" and len(amounts) > 1:
        state = "multiple_or_time_dependent"
        reasons.append("multiple_amounts_in_cell")
    elif state == "not_displayed" and not raw:
        state = "not_displayed"
    elif state == "not_displayed" and raw:
        state = "unparsed"
        reasons.append("no_single_price_amount")
    if state != "numeric_candidate" and not reasons:
        reasons.append("non_numeric_or_unresolved_state")
    return {
        "raw_displayed_price": raw,
        "raw_amount_text": displayed_amount,
        # The unverified visible number is useful for manual triage even when
        # comparison is forbidden. A separate quote candidate is deliberately
        # stricter and cannot bypass source-review or inventory health gates.
        "observed_single_amount_decimal": observed_single_amount_decimal,
        "review_quote_amount_decimal": review_quote_amount_decimal,
        "review_quote_candidate": review_quote_amount_decimal is not None,
        # A page that prints no region or plan lists its global standard rate.
        "region_applicability": ("explicit_scope" if region else
                                 "conflicting" if region_conflict else "assumed_global"),
        "tier_applicability": ("explicit_scope" if tier else
                               "conflicting" if tier_conflict else "assumed_standard"),
        "currency_attribution": (
            "dollar_sign_assumed_usd" if dollar_assumed else
            "explicit_currency_code" if currency else
            "unqualified_symbol" if "$" in raw else "unresolved"
        ),
        "price_state": state,
        "currency": currency,
        "billing_unit": unit,
        "price_dimension": dimension,
        "model_or_service": model,
        "region": region,
        "tier_or_plan": tier,
        "normalized_amount_decimal": normalized,
        "normalization_blockers": reasons,
        "comparable_candidate": bool(normalized is not None and not reasons),
    }
