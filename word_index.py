"""Compact shared English wordlist index for LastWord and MiniGames (Word Bomb).

Loads ``assets/words_en.txt`` once via ``asyncio.to_thread`` into 2-character
prefix-packed UTF-8 byte blobs (~6 MB RSS for ~806k words instead of ~250 MB of
duplicated Python sets and prefix lists).
"""

from __future__ import annotations

import asyncio
import logging
import os
import string
import threading
import weakref
from pathlib import Path
from typing import Iterator

log = logging.getLogger(__name__)

DEFAULT_WORDS_PATH = str(Path(__file__).resolve().parent / "assets" / "words_en.txt")


class WordIndex:
    """Memory-compact word lookup, prefix query, and Word Bomb n-gram index."""

    __slots__ = (
        "path",
        "_short_words",
        "_buckets",
        "_prefix1_counts",
        "_count",
        "_bomb_buckets",
        "_bomb_lock",
    )

    def __init__(
        self,
        path: str,
        short_words: frozenset[str],
        buckets: dict[str, bytes],
        prefix1_counts: dict[str, int],
        count: int,
    ) -> None:
        self.path = path
        self._short_words = short_words
        self._buckets = buckets
        self._prefix1_counts = prefix1_counts
        self._count = count
        self._bomb_buckets: dict[str, dict[str, list[str]]] | None = None
        self._bomb_lock = threading.Lock()

    def __len__(self) -> int:
        return self._count

    def __bool__(self) -> bool:
        return self._count > 0

    def contains(self, word: str) -> bool:
        if not isinstance(word, str):
            return False
        w = word.strip().lower()
        if not w or "\n" in w or "\r" in w:
            return False
        if len(w) < 2:
            return w in self._short_words
        bucket = self._buckets.get(w[:2])
        if bucket is None:
            return False
        needle = ("\n" + w[2:] + "\n").encode("utf-8")
        return needle in bucket

    def __contains__(self, word: object) -> bool:
        if not isinstance(word, str):
            return False
        return self.contains(word)

    def __iter__(self) -> Iterator[str]:
        for w in sorted(self._short_words):
            yield w
        for p2, blob in self._buckets.items():
            # blob starts and ends with b"\n"
            for suf in blob[1:-1].decode("utf-8").split("\n"):
                yield p2 + suf

    def _iter_prefix(self, prefix: str, *, min_len: int = 3) -> Iterator[str]:
        p = prefix.strip().lower()
        if not p:
            return
        if len(p) == 1:
            if min_len <= 1 and p in self._short_words:
                yield p
            for p2, blob in self._buckets.items():
                if not p2.startswith(p):
                    continue
                min_suf_len = max(0, min_len - 2)
                for suf in blob[1:-1].decode("utf-8").split("\n"):
                    if len(suf) >= min_suf_len:
                        yield p2 + suf
            return

        p2 = p[:2]
        blob = self._buckets.get(p2)
        if blob is None:
            return
        sub = p[2:]
        min_suf_len = max(0, min_len - 2)
        for suf in blob[1:-1].decode("utf-8").split("\n"):
            if len(suf) >= min_suf_len and (not sub or suf.startswith(sub)):
                yield p2 + suf

    def prefix_count(self, prefix: str, *, min_len: int = 3) -> int:
        p = prefix.strip().lower()
        if not p:
            return 0
        if len(p) == 1 and min_len == 3:
            return self._prefix1_counts.get(p, 0)
        return sum(1 for _ in self._iter_prefix(p, min_len=min_len))

    def count_prefix_available(
        self,
        prefix: str,
        *,
        min_len: int = 3,
        exclude: set[str] | frozenset[str] = frozenset(),
        limit: int | None = None,
    ) -> int:
        avail = 0
        for w in self._iter_prefix(prefix, min_len=min_len):
            if w not in exclude:
                avail += 1
                if limit is not None and avail >= limit:
                    return avail
        return avail

    def words_with_prefix(
        self,
        prefix: str,
        *,
        min_len: int = 3,
        limit: int | None = None,
    ) -> list[str]:
        out: list[str] = []
        for w in self._iter_prefix(prefix, min_len=min_len):
            out.append(w)
            if limit is not None and len(out) >= limit:
                break
        return out

    def viable_single_prefixes(
        self,
        *,
        min_words: int = 50,
        min_len: int = 3,
        uppercase: bool = False,
    ) -> list[str]:
        letters = string.ascii_uppercase if uppercase else string.ascii_lowercase
        return [
            ch for ch in letters
            if self.prefix_count(ch.lower(), min_len=min_len) >= min_words
        ]

    def get_bomb_buckets(
        self,
        *,
        max_per_frag: int = 60,
        min_word_len: int = 3,
    ) -> dict[str, dict[str, list[str]]]:
        """Build/return shared Word Bomb 2-char and 3-char substring buckets."""
        with self._bomb_lock:
            if self._bomb_buckets is not None:
                return self._bomb_buckets
            two: dict[str, list[str]] = {}
            three: dict[str, list[str]] = {}
            for w in self:
                if len(w) < min_word_len or not w.isalpha():
                    continue
                seen_two: set[str] = set()
                for i in range(len(w) - 1):
                    sub = w[i : i + 2]
                    if sub not in seen_two:
                        seen_two.add(sub)
                        bucket = two.setdefault(sub, [])
                        if len(bucket) < max_per_frag:
                            bucket.append(w)
                seen_three: set[str] = set()
                for i in range(len(w) - 2):
                    sub = w[i : i + 3]
                    if sub not in seen_three:
                        seen_three.add(sub)
                        bucket = three.setdefault(sub, [])
                        if len(bucket) < max_per_frag:
                            bucket.append(w)
            self._bomb_buckets = {"two": two, "three": three}
            return self._bomb_buckets

    async def aget_bomb_buckets(
        self,
        *,
        max_per_frag: int = 60,
        min_word_len: int = 3,
    ) -> dict[str, dict[str, list[str]]]:
        if self._bomb_buckets is not None:
            return self._bomb_buckets
        return await asyncio.to_thread(
            self.get_bomb_buckets,
            max_per_frag=max_per_frag,
            min_word_len=min_word_len,
        )


def _resolve_words_path(path: str | os.PathLike[str] | None) -> str:
    if path is None:
        return DEFAULT_WORDS_PATH
    p = Path(path)
    if not p.is_absolute() and not p.exists():
        candidate = Path(__file__).resolve().parent / p
        if candidate.exists():
            p = candidate
    return str(p.resolve())


def load_word_index_sync(path: str | os.PathLike[str] | None = None) -> WordIndex:
    """Synchronously read and pack a wordlist file into a WordIndex."""
    resolved = _resolve_words_path(path)
    short_words: set[str] = set()
    buckets_raw: dict[str, set[str]] = {}

    try:
        with open(resolved, "r", encoding="utf-8") as fh:
            for line in fh:
                w = line.strip().lower()
                if not w or "\n" in w or "\r" in w:
                    continue
                if len(w) < 2:
                    short_words.add(w)
                else:
                    buckets_raw.setdefault(w[:2], set()).add(w[2:])
    except FileNotFoundError:
        log.warning("word_index dictionary missing at %s", resolved)
        return WordIndex(resolved, frozenset(), {}, {}, 0)

    buckets: dict[str, bytes] = {}
    prefix1_counts: dict[str, int] = {}
    count = len(short_words)

    for p2 in sorted(buckets_raw):
        suffixes = sorted(buckets_raw.pop(p2))
        count += len(suffixes)
        p1 = p2[0]
        playable = sum(1 for s in suffixes if len(s) >= 1)
        if playable:
            prefix1_counts[p1] = prefix1_counts.get(p1, 0) + playable
        buckets[p2] = ("\n" + "\n".join(suffixes) + "\n").encode("utf-8")

    log.info(
        "word_index: loaded %d words (%d 2-char buckets) from %s",
        count,
        len(buckets),
        resolved,
    )
    return WordIndex(resolved, frozenset(short_words), buckets, prefix1_counts, count)


_index_cache: dict[str, WordIndex] = {}
_index_cache_lock = threading.Lock()
_loop_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _get_loop_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _loop_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _loop_locks[loop] = lock
    return lock


async def get_word_index(
    path: str | os.PathLike[str] | None = None,
    *,
    with_bomb_buckets: bool = False,
) -> WordIndex:
    """Return the shared WordIndex singleton for ``path``, loading once off-loop."""
    resolved = _resolve_words_path(path)
    with _index_cache_lock:
        cached = _index_cache.get(resolved)
    if cached is not None:
        if with_bomb_buckets and cached:
            await cached.aget_bomb_buckets()
        return cached

    async with _get_loop_lock():
        with _index_cache_lock:
            cached = _index_cache.get(resolved)
        if cached is None:
            idx = await asyncio.to_thread(load_word_index_sync, resolved)
            with _index_cache_lock:
                # Avoid caching missing-file empties so a later write can succeed.
                if idx:
                    _index_cache[resolved] = idx
                cached = idx
        if with_bomb_buckets and cached:
            await cached.aget_bomb_buckets()
        return cached


def clear_word_index_cache() -> None:
    """Clear the cached WordIndex singletons (for tests)."""
    with _index_cache_lock:
        _index_cache.clear()
