from aimtrainer_overlay.app import ScoreFilter


def feed(f, values, target=100):
    return [f.feed(v, target) for v in values]


def test_score_filter_needs_repeats_and_rejects_misreads():
    f = ScoreFilter(needed=2, max_jump=10)
    assert feed(f, [0, 0]) == [None, 0]
    assert feed(f, [1, 1, 2, 2]) == [None, 1, None, 2]
    assert feed(f, [341, 341]) == [None, None]       # out of range
    assert feed(f, [1, 1]) == [None, None]           # cannot go down
    assert feed(f, [30, 30]) == [None, None]         # too big a jump
    assert feed(f, [3, 3, None]) == [None, 3, None]


def test_score_filter_first_reading_must_be_small():
    f = ScoreFilter(needed=1)
    assert f.feed(57, 100) is None
    f.reset()
    assert f.feed(0, 100) == 0
