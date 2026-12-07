"""Unit tests for ID generation, encoding and validation (no Docker needed)."""
import threading

import pytest

from app.core.encoder import (
    BASE62_ALPHABET,
    base62_encode,
    collision_probability,
    snowflake_to_short_code,
)
from app.core.snowflake import (
    MAX_SEQUENCE,
    ClockMovedBackwardsError,
    SnowflakeGenerator,
    WorkerIdUnavailableError,
    parse_snowflake,
)
from app.core.validators import ValidationError, validate_alias, validate_long_url


def test_ids_are_unique_and_increasing():
    gen = SnowflakeGenerator(worker_id=7)
    ids = [gen.next_id() for _ in range(50_000)]
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)
    assert all(i.bit_length() <= 63 for i in ids)


def test_id_generation_is_atomic_across_threads():
    gen = SnowflakeGenerator(worker_id=3)
    results: list[int] = []
    lock = threading.Lock()

    def work():
        local = [gen.next_id() for _ in range(5_000)]
        with lock:
            results.extend(local)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 40_000
    assert len(set(results)) == 40_000


def test_different_workers_never_collide_in_same_millisecond(monkeypatch):
    a, b = SnowflakeGenerator(worker_id=1), SnowflakeGenerator(worker_id=2)
    monkeypatch.setattr(SnowflakeGenerator, "_now_ms", staticmethod(lambda: 1_800_000_000_000))
    assert a.next_id() != b.next_id()


def test_parse_round_trip():
    gen = SnowflakeGenerator(worker_id=1023)
    parts = parse_snowflake(gen.next_id())
    assert parts["worker_id"] == 1023
    assert 0 <= parts["sequence"] <= MAX_SEQUENCE


def test_sequence_overflow_waits_for_next_millisecond(monkeypatch):
    clock = iter([1_800_000_000_000] * (MAX_SEQUENCE + 2) + [1_800_000_000_001] * 10)
    monkeypatch.setattr(SnowflakeGenerator, "_now_ms", staticmethod(lambda: next(clock)))
    gen = SnowflakeGenerator(worker_id=1)
    ids = [gen.next_id() for _ in range(MAX_SEQUENCE + 2)]
    assert len(set(ids)) == len(ids)
    assert parse_snowflake(ids[-1])["sequence"] == 0


def test_large_clock_rollback_is_refused(monkeypatch):
    times = iter([1_800_000_000_000, 1_799_999_999_000])
    monkeypatch.setattr(SnowflakeGenerator, "_now_ms", staticmethod(lambda: next(times)))
    gen = SnowflakeGenerator(worker_id=1)
    gen.next_id()
    with pytest.raises(ClockMovedBackwardsError):
        gen.next_id()


def test_no_worker_id_means_no_ids():
    gen = SnowflakeGenerator()
    with pytest.raises(WorkerIdUnavailableError):
        gen.next_id()
    with pytest.raises(ValueError):
        gen.set_worker_id(1024)


def test_base62():
    assert base62_encode(0) == "0"
    assert base62_encode(61) == "z"
    assert base62_encode(62) == "10"


def test_short_code_is_fixed_length_and_deterministic():
    gen = SnowflakeGenerator(worker_id=5)
    for _ in range(1000):
        sid = gen.next_id()
        code = snowflake_to_short_code(sid)
        assert len(code) == 7
        assert set(code) <= set(BASE62_ALPHABET)
        assert code == snowflake_to_short_code(sid)


def test_consecutive_ids_give_unrelated_codes():
    gen = SnowflakeGenerator(worker_id=5)
    a, b = snowflake_to_short_code(gen.next_id()), snowflake_to_short_code(gen.next_id())
    assert a[:3] != b[:3] or a[3:] != b[3:]


def test_collision_math_matches_birthday_bound():
    assert collision_probability(1_000) < 1e-6
    assert 0.4 < collision_probability(2_200_000) < 0.6


@pytest.mark.parametrize("url", ["https://example.com", "http://a.b/c?d=e#f"])
def test_valid_urls(url):
    assert validate_long_url(url, 2048) == url


@pytest.mark.parametrize("url", ["ftp://x.com", "example.com", "javascript:alert(1)", "https://"])
def test_invalid_urls(url):
    with pytest.raises(ValidationError):
        validate_long_url(url, 2048)


def test_url_pointing_to_ourselves_is_rejected():
    with pytest.raises(ValidationError):
        validate_long_url("https://sho.rt/abc", 2048, own_host="sho.rt")


@pytest.mark.parametrize("alias", ["my-link", "abc", "A_b-9"])
def test_valid_aliases(alias):
    assert validate_alias(alias) == alias


@pytest.mark.parametrize("alias", ["ab", "has space", "x" * 33, "shorten", "API", "bad/slash"])
def test_invalid_aliases(alias):
    with pytest.raises(ValidationError):
        validate_alias(alias)
