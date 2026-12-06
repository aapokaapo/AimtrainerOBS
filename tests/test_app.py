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


def test_score_filter_recovers_from_an_accepted_misread():
    f = ScoreFilter(needed=2, max_jump=10, trust_after=5)
    assert feed(f, [5, 5]) == [None, 5]
    assert feed(f, [15, 15]) == [None, 15]           # misread "5" as "15", accepted
    assert feed(f, [6, 6, 6, 6]) == [None, None, None, None]
    assert f.feed(6, 100) == 6                       # read 5 times in a row: trusted
    assert feed(f, [7, 7]) == [None, 7]


def test_score_filter_trusts_a_steady_reading_when_started_mid_run():
    f = ScoreFilter(needed=2, max_jump=10, trust_after=4)
    assert feed(f, [40, 40, 40, 40]) == [None, None, None, 40]


def test_score_filter_first_reading_must_be_small():
    f = ScoreFilter(needed=1)
    assert f.feed(57, 100) is None
    f.reset()
    assert f.feed(0, 100) == 0


def test_old_loading_config_gets_colour_check(tmp_path):
    import json

    from aimtrainer_overlay.config import load_config

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"detection": {"loading": {
        "type": "text_amount", "region": [0.1, 0.8, 0.7, 0.1], "min_words": 5}}}))
    loading = load_config(path)["detection"]["loading"]
    assert loading["type"] == "all"
    assert loading["probes"][0]["type"] == "color"
    assert loading["probes"][1]["type"] == "text_amount"
    assert loading["probes"][1]["region"] == [0.1, 0.8, 0.7, 0.1]


def test_score_filter_accepts_one_more_kill_sooner():
    f = ScoreFilter(needed=3)
    assert feed(f, [4, 4, 4]) == [None, None, 4]
    assert feed(f, [5, 5]) == [None, 5]        # +1: two readings are enough
    assert feed(f, [7, 7, 7]) == [None, None, 7]  # bigger steps still need three
