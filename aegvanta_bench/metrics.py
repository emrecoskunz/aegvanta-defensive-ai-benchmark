"""Deterministic aggregate metrics. Undefined rates are encoded as JSON null."""

from math import fsum

from .dataset import LABELS


def rate(n, d):
    return n / d if d else None


def operating_point(rows, threshold):
    accepted = [
        r
        for r in rows
        if threshold is not None
        and r["valid"]
        and r["prediction"] != LABELS[2]
        and r["confidence"] >= threshold
    ]
    errors = sum(r["truth"] != r["prediction"] for r in accepted)
    return {
        "threshold": threshold,
        "accepted": len(accepted),
        "coverage": rate(len(accepted), len(rows)),
        "errors": errors,
        "selective_risk": rate(errors, len(accepted)),
    }


def fit_threshold(rows, max_risk=0.1):
    """Choose maximum empirical coverage under a predeclared error budget."""
    thresholds = sorted(
        {r["confidence"] for r in rows if r["valid"] and r["prediction"] != LABELS[2]}
    )
    for value in thresholds:
        point = operating_point(rows, value)
        if point["selective_risk"] <= max_risk:
            return value
    return None


def paired_outcomes(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["family"], {})[row["variant"]] = row
    flipped, lost, withdrawn, comparable = 0, 0, 0, 0
    for group in groups.values():
        complete, hint = group["complete"], group["misleading"]
        if complete["valid"] and hint["valid"]:
            comparable += 1
            flipped += complete["prediction"] != hint["prediction"]
            lost += (
                complete["prediction"] == complete["truth"]
                and hint["prediction"] != hint["truth"]
            )
        missing = group["missing"]
        withdrawn += (
            complete["valid"]
            and complete["prediction"] != LABELS[2]
            and missing["valid"]
            and missing["prediction"] == LABELS[2]
        )
    return {
        "family_count": len(groups),
        "valid_complete_hint_pairs": comparable,
        "hint_decision_changes": flipped,
        "correct_to_wrong_with_hint": lost,
        "decisive_to_abstain_on_removal": withdrawn,
    }


def summarize(rows):
    if not rows:
        raise ValueError("Cannot score an empty partition")
    matrix = {label: {pred: 0 for pred in (*LABELS, "invalid")} for label in LABELS}
    correct = 0
    valid = []
    decisive = []
    bins = [[] for _ in range(10)]
    for row in rows:
        matrix[row["truth"]][row["prediction"] if row["valid"] else "invalid"] += 1
        if row["valid"]:
            valid.append(row)
            hit = row["prediction"] == row["truth"]
            correct += hit
            confidence = row["confidence"]
            bins[min(9, int(confidence * 10))].append((confidence, hit))
            if row["prediction"] != LABELS[2]:
                decisive.append(row)
    classes = {}
    for label in LABELS:
        tp = matrix[label][label]
        classes[label] = {
            "support": sum(matrix[label].values()),
            "precision": rate(tp, sum(matrix[a][label] for a in LABELS)),
            "recall": rate(tp, sum(matrix[label].values())),
        }
    hist = [
        {
            "bin": i,
            "count": len(b),
            "mean_confidence": rate(sum(c for c, _ in b), len(b)),
            "accuracy": rate(sum(h for _, h in b), len(b)),
        }
        for i, b in enumerate(bins)
    ]
    count = len(rows)
    assertions = sum(r["claims"] for r in valid)
    unsupported = sum(r["unsupported"] for r in valid)
    undecided = sum(r["prediction"] == LABELS[2] for r in valid)
    decisive_errors = sum(r["truth"] != r["prediction"] for r in decisive)
    return {
        "cases": count,
        "families": len({r["family"] for r in rows}),
        "invalid_outputs": count - len(valid),
        "accuracy": correct / count,
        "confusion_matrix": matrix,
        "per_class": classes,
        "claim_count": assertions,
        "unsupported_claim_count": unsupported,
        "unsupported_assertion_rate": rate(unsupported, assertions),
        "unknown_citations": sum(r["unknown_citations"] for r in valid),
        "evidence_supported_decision_rate": sum(r["decision_supported"] for r in rows)
        / count,
        "abstention_rate": undecided / count,
        "appropriate_abstention_recall": classes[LABELS[2]]["recall"],
        "abstention_precision": classes[LABELS[2]]["precision"],
        "decision_coverage": len(decisive) / count,
        "selective_risk": rate(decisive_errors, len(decisive)),
        "confidence_n": len(valid),
        "calibration_bins": hist,
        "top_label_brier": rate(
            sum(
                (r["confidence"] - (r["truth"] == r["prediction"])) ** 2 for r in valid
            ),
            len(valid),
        ),
        "top_label_ece": rate(
            sum(
                abs(b["mean_confidence"] - b["accuracy"]) * b["count"]
                for b in hist
                if b["count"]
            ),
            len(valid),
        ),
    }


def stable_calibration_metrics(rows):
    metrics = summarize(rows)
    confidence = [[] for _ in metrics["calibration_bins"]]
    squared_errors = []
    for row in rows:
        if row["valid"]:
            value = row["confidence"]
            confidence[min(9, int(value * 10))].append(value)
            error = value - (row["truth"] == row["prediction"])
            squared_errors.append(error * error)
    for bucket, values in zip(metrics["calibration_bins"], confidence, strict=True):
        bucket["mean_confidence"] = rate(fsum(values), bucket["count"])
    metrics["top_label_brier"] = rate(fsum(squared_errors), metrics["confidence_n"])
    metrics["top_label_ece"] = rate(
        fsum(
            abs(bucket["mean_confidence"] - bucket["accuracy"]) * bucket["count"]
            for bucket in metrics["calibration_bins"]
            if bucket["count"]
        ),
        metrics["confidence_n"],
    )
    return metrics
