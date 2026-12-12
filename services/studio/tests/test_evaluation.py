from itertools import permutations
import math
import random

import pytest

from studio.evaluation import evaluate


def test_maximize_count_before_iou_sum():
    # The perfect pair alone scores 1.0. Two valid alternatives total only 0.8.
    result = evaluate([(0, 10), (0, 4)], [(0, 10), (6, 10)], threshold=.4)
    assert result["matched"] == result["ref_count"] == result["pred_count"] == 2
    assert result["recall"] == result["precision"] == 1
    assert result["matches"] == [
        {"ref_index": 0, "pred_index": 1, "iou": .4},
        {"ref_index": 1, "pred_index": 0, "iou": .4},
    ]


def test_choose_highest_total_iou_for_equal_counts():
    result = evaluate([(0, 10), (2, 12)], [(1, 11), (0, 10)])
    assert result["matched"] == 2
    assert result["iou_sum"] == pytest.approx(1 + 9/11)
    assert [m["pred_index"] for m in result["matches"]] == [1, 0]


def test_one_joined_clip_cannot_match_two_songs_and_duplicates_cannot_inflate_time():
    songs = [(0, 10), (10, 20)]
    joined = evaluate(songs, [(0, 20)])
    assert joined["matched"] == 1
    assert joined["recall"] == .5 and joined["precision"] == 1
    assert joined["coverage"] == joined["purity"] == 1
    assert len(joined["missed"]) == 1 and not joined["extras"]
    duplicate = evaluate(songs, songs + songs)
    assert duplicate["matched"] == 2 and duplicate["precision"] == .5
    assert duplicate["predicted_seconds"] == duplicate["overlap_seconds"] == 20
    assert len(duplicate["extras"]) == 2


def test_independent_unions_and_original_indices_with_unsorted_overlapping_intervals():
    result = evaluate([(10, 20), (0, 12)], [(0, 8), (15, 25), (0, 9)])
    assert result["reference_seconds"] == 20
    assert result["predicted_seconds"] == 19
    assert result["overlap_seconds"] == 14
    assert result["coverage"] == pytest.approx(14/20)
    assert result["purity"] == pytest.approx(14/19)
    assert result["missed"] == [0] and result["extras"] == [0, 1]
    assert result["matches"] == [{"ref_index": 1, "pred_index": 2, "iou": .75}]


@pytest.mark.parametrize("reference,predicted", [([], []), ([(0, 1)], []), ([], [(0, 1)]), ([(1, 2)], [(0, 1)])])
def test_empty_and_touching_intervals(reference, predicted):
    result = evaluate(reference, predicted)
    assert result["matched"] == result["overlap_seconds"] == result["iou_sum"] == 0
    assert not result["matches"]
    assert result["missed"] == list(range(len(reference)))
    assert result["extras"] == list(range(len(predicted)))
    for name in ("precision", "recall", "coverage", "purity"):
        assert result[name] == 0


@pytest.mark.parametrize("bad", [(0, 0), (4, 2), (-2, 1), (0, math.inf), (math.nan, 1), (True, 2),
                                 (1, "2"), (0,), (0, 1, 2), None])
def test_invalid_intervals_are_rejected_with_original_index(bad):
    with pytest.raises(ValueError, match=r"reference\[1\]"):
        evaluate([(0, 1), bad], [])
    with pytest.raises(ValueError, match=r"predicted\[0\]"):
        evaluate([], [bad])


@pytest.mark.parametrize("bad", [-.1, 1.2, math.nan, math.inf, "0.5", True])
def test_invalid_thresholds(bad):
    with pytest.raises(ValueError, match="threshold"):
        evaluate([], [], bad)


def test_ambiguous_rectangular_assignments_agree_with_exhaustive_search():
    rng = random.Random(83)
    for _ in range(100):
        reference, predicted = [[(rng.randrange(7), rng.randrange(7, 14)) for _ in range(rng.randint(1, 5))]
                                for _ in range(2)]
        threshold = rng.choice([.25, .5, .75, 1])
        small, large = sorted([reference, predicted], key=len)
        best = (0, 0)
        for assignment in permutations(large, len(small)):
            scores = [(min(b, d) - max(a, c)) / (max(b, d) - min(a, c))
                      for (a, b), (c, d) in zip(small, assignment)]
            valid = [s for s in scores if s >= threshold]
            best = max(best, (len(valid), sum(valid)))
        result = evaluate(reference, predicted, threshold)
        assert result["matched"] == best[0]
        assert result["iou_sum"] == pytest.approx(best[1])
        for index in ("ref_index", "pred_index"):
            assert len({pair[index] for pair in result["matches"]}) == best[0]
