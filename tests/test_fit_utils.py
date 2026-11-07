import pytest

from garmin_analytics.ingest.fit_utils import semicircles_to_degrees


def test_zero_is_zero():
    assert semicircles_to_degrees(0) == 0


def test_half_range_is_90_degrees():
    assert semicircles_to_degrees(2**30) == 90
    assert semicircles_to_degrees(-(2**30)) == -90


def test_full_range_is_180_degrees():
    assert semicircles_to_degrees(-(2**31)) == -180


def test_west_lafayette_is_roughly_right():
    # About 40.42 N, 86.91 W
    lat = semicircles_to_degrees(482_249_000)
    lon = semicircles_to_degrees(-1_036_870_000)
    assert lat == pytest.approx(40.42, abs=0.01)
    assert lon == pytest.approx(-86.91, abs=0.01)


def test_none_stays_none():
    assert semicircles_to_degrees(None) is None
