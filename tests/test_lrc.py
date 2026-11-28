from lyricpi.lrc import parse_lrc, parse_plain
from lyricpi.state import LyricLine


def test_two_and_three_digit_fractions():
    lines = parse_lrc("[00:01.50]two digits\n[00:02.250]three digits\n[00:03.5]one digit")
    assert [(ln.t_ms, ln.text) for ln in lines] == [
        (1500, "two digits"),
        (2250, "three digits"),
        (3500, "one digit"),
    ]


def test_minutes_and_missing_fraction():
    assert parse_lrc("[02:05]no fraction")[0].t_ms == 125_000
    assert parse_lrc("[1:02.03]short minutes")[0].t_ms == 62_030


def test_colon_fraction_variant():
    assert parse_lrc("[00:12:34]colon")[0].t_ms == 12_340


def test_repeated_timestamps_make_one_line_each_in_time_order():
    lines = parse_lrc("[00:10.00][00:30.00]chorus\n[00:20.00]verse")
    assert [(ln.t_ms, ln.text) for ln in lines] == [(10_000, "chorus"), (20_000, "verse"), (30_000, "chorus")]


def test_metadata_and_untimed_text_are_ignored():
    text = "[ar:Someone]\n[ti:Title]\n[offset:+250]\n[length: 03:20]\nstray words\n[00:01.00]real line"
    assert parse_lrc(text) == (LyricLine(1000, "real line"),)


def test_empty_timed_lines_are_kept_as_breaks():
    lines = parse_lrc("[00:01.00]hello\n[00:05.00]\n[00:09.00]  \n[00:12.00]again")
    assert [ln.text for ln in lines] == ["hello", "", "", "again"]


def test_out_of_order_input_is_sorted_and_crlf_handled():
    lines = parse_lrc("[00:09.00]late\r\n[00:01.00]early\r\n")
    assert [ln.text for ln in lines] == ["early", "late"]


def test_word_level_stamps_are_stripped():
    assert parse_lrc("[00:01.00]<00:01.00>hello <00:01.50>world")[0].text == "hello world"


def test_plain_lyrics_keep_blank_lines_as_breaks():
    lines = parse_plain("one\ntwo\n\nthree\n")
    assert [(ln.t_ms, ln.text) for ln in lines] == [(None, "one"), (None, "two"), (None, ""), (None, "three")]
