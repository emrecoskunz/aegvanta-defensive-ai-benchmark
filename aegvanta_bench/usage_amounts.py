"""Exact decimal arithmetic for usage estimates and prospective budgets."""

from decimal import Context, Decimal, Inexact, InvalidOperation, localcontext

MAX_COST_PRECISION = 4096


def nonnegative_decimal(value):
    if type(value) not in (str, int):
        raise ValueError("USD amounts must be decimal strings or integers")
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("Invalid USD amount") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError("USD amounts must be finite and nonnegative")
    return amount


def exact_costs(terms_by_model, *, denominator=1_000_000):
    terms = [
        (tokens, rate)
        for model_terms in terms_by_model.values()
        for tokens, rate in model_terms
    ]
    if not terms:
        return dict.fromkeys(terms_by_model, Decimal(0)), Decimal(0)

    lowest_place = min(rate.as_tuple().exponent for _, rate in terms)
    highest_place = max(
        tokens.adjusted() + rate.adjusted() + 1 for tokens, rate in terms
    )
    # Allow for the product and for carries when summing all rates.
    precision = highest_place - lowest_place + len(str(len(terms))) + 1
    with localcontext(Context(prec=min(precision, MAX_COST_PRECISION))) as context:
        # A rounded amount must not qualify for metering or spending.
        context.traps[Inexact] = True
        amounts = {
            model: sum((tokens * rate for tokens, rate in model_terms), Decimal(0))
            / Decimal(denominator)
            for model, model_terms in terms_by_model.items()
        }
        return amounts, sum(amounts.values(), Decimal(0))


def receipt_cost(lines):
    if not isinstance(lines, list) or not lines:
        raise ValueError("Missing usage line items")
    kinds = set()
    terms = []
    for item in lines:
        if not isinstance(item, dict):
            raise ValueError("Usage line item must be an object")
        kind, tokens = item["kind"], item["tokens"]
        if not isinstance(kind, str) or not kind.strip() or kind in kinds:
            raise ValueError("Invalid or duplicate usage bucket")
        if type(tokens) is not int or tokens < 0:
            raise ValueError("Invalid token count")
        rate = nonnegative_decimal(str(item["usd_per_million"]))
        terms.append((Decimal(tokens), rate))
        kinds.add(kind)
    _, total = exact_costs({"receipt": terms})
    return total
