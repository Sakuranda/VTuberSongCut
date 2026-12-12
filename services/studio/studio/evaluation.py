"""Song-level one-to-one matching and independent timeline coverage, in seconds."""
from math import fsum, inf, isfinite
from numbers import Real

Interval = tuple[float, float]


def _number(value):
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)


def _intervals(rows, name):
    result = []
    for index, pair in enumerate(rows):
        try:
            start, end = pair
            if _number(start) and _number(end) and 0 <= start < end:
                result.append((float(start), float(end)))
                continue
        except (TypeError, ValueError, OverflowError):
            pass
        raise ValueError(f"{name}[{index}] must contain finite seconds with 0 <= start < end")
    return result


def _seconds(reference, predicted):
    """Sweep all endpoints. A track contributes once while any of its intervals is open."""
    events = []
    for track, intervals in enumerate((reference, predicted)):
        for start, end in intervals:
            events.extend(((start, track, 1), (end, track, -1)))
    active = [0, 0]
    previous = ref = pred = overlap = 0.
    for time, track, change in sorted(events):
        elapsed = time - previous
        if active[0]:
            ref += elapsed
        if active[1]:
            pred += elapsed
        if active[0] and active[1]:
            overlap += elapsed
        active[track] += change
        previous = time
    return ref, pred, overlap


def _assignment(costs):
    """Rectangular Hungarian algorithm. Each row gets a distinct column, rows <= columns."""
    rows, cols = len(costs), len(costs[0])
    # Column zero is the root of each alternating path. Row zero means unassigned.
    u, v = [0.] * (rows + 1), [0.] * (cols + 1)
    owner, parent = [0] * (cols + 1), [0] * (cols + 1)
    for row in range(1, rows + 1):
        owner[0] = row
        slack, visited = [inf] * (cols + 1), [False] * (cols + 1)
        col = 0
        while owner[col]:
            visited[col] = True
            current = owner[col]
            delta, target = inf, 0
            for j in range(1, cols + 1):
                if not visited[j]:
                    reduced = costs[current - 1][j - 1] - u[current] - v[j]
                    if reduced < slack[j]:
                        slack[j], parent[j] = reduced, col
                    if slack[j] < delta:
                        delta, target = slack[j], j
            for j in range(cols + 1):
                if visited[j]:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    slack[j] -= delta
            col = target
        while col:
            owner[col] = owner[parent[col]]
            col = parent[col]
    return [(owner[j] - 1, j - 1) for j in range(1, cols + 1) if owner[j]]


def _matches(reference, predicted, threshold):
    scores = {}
    for i, (a, b) in enumerate(reference):
        for j, (c, d) in enumerate(predicted):
            intersection = min(b, d) - max(a, c)
            if intersection > 0:
                iou = intersection / (max(b, d) - min(a, c))
                if iou >= threshold:
                    scores[i, j] = iou
    rows = sorted({i for i, j in scores})
    cols = sorted({j for i, j in scores})
    if len(scores) == len(rows) == len(cols):
        return scores  # Common case for already segmented, non-overlapping songs.
    # Each eligible edge costs 0..1. One ineligible edge outweighs every
    # possible IoU improvement, so match count is always optimized first.
    penalty = min(len(rows), len(cols)) + 1
    costs = [[1 - scores[i, j] if (i, j) in scores else penalty for j in cols] for i in rows]
    if len(rows) > len(cols):
        pairs = ((rows[j], cols[i]) for i, j in _assignment(list(zip(*costs))))
    else:
        pairs = ((rows[i], cols[j]) for i, j in _assignment(costs))
    return {key: scores[key] for key in pairs if key in scores}


def evaluate(reference: list[Interval], predicted: list[Interval], threshold: float = .5) -> dict:
    """Compare half-open intervals, returning ratios in [0, 1] and zero-based input indices.

    Maximize the number of pairs with positive overlap and IoU >= threshold,
    then maximize their total IoU. Durations use unions independently of matching.
    Ratios with a zero denominator are reported as 0.0.
    """
    if not _number(threshold) or not 0 <= threshold <= 1:
        raise ValueError("threshold must be a finite number between 0 and 1")
    ref = _intervals(reference, "reference")
    pred = _intervals(predicted, "predicted")
    ref_seconds, pred_seconds, overlap = _seconds(ref, pred)
    pairs = _matches(ref, pred, threshold)
    hits = len(pairs)
    used_ref = {i for i, j in pairs}
    used_pred = {j for i, j in pairs}
    return {
        "ref_count": len(ref), "pred_count": len(pred), "matched": hits,
        "recall": hits / len(ref) if ref else 0.,
        "precision": hits / len(pred) if pred else 0.,
        "coverage": overlap / ref_seconds if ref_seconds else 0.,
        "purity": overlap / pred_seconds if pred_seconds else 0.,
        "reference_seconds": ref_seconds, "predicted_seconds": pred_seconds,
        "overlap_seconds": overlap,
        "missed": [i for i in range(len(ref)) if i not in used_ref],
        "extras": [j for j in range(len(pred)) if j not in used_pred],
        "matches": [{"ref_index": i, "pred_index": j, "iou": pairs[i, j]} for i, j in sorted(pairs)],
        "iou_sum": fsum(pairs.values()),
    }
