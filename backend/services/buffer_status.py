"""Measure contiguous cached DASH media without fetching or warming it."""

import asyncio
import json
import os
import re
from collections.abc import Sequence

from services import cache, manifest, stream_owner
from services.mp4_index import SegmentTable


def _disk_has_range(url: str, start: int, end: int, identity: str | None) -> bool:
    _, path = cache.get_segment_disk_key(url, start, end, identity)
    try:
        size = end - start + 1
        if os.path.getsize(path) != size:
            return False
        with open(f"{path}.meta", encoding="utf-8") as handle:
            meta = json.load(handle)
        return (
            isinstance(meta, dict)
            and meta.get("size") == size
            and re.fullmatch(rf"bytes {start}-{end}/(?:\d+|\*)", str(meta.get("content_range"))) is not None
        )
    except (OSError, ValueError):
        return False


def _cached_end(
    table: SegmentTable, first: int, url: str, identity: str | None, memory_ranges: list[tuple[int, int]],
) -> float:
    # Scan the memory snapshot once in byte order. A single entry must
    # cover the requested span, just as when the proxy serves it.
    ranges = iter(sorted(memory_ranges))
    candidate = next(ranges, None)
    furthest_end = -1
    for i in range(first, len(table.offsets)):
        start = table.offsets[i]
        end = start + table.sizes[i] - 1
        while candidate is not None and candidate[0] <= start:
            furthest_end = max(furthest_end, candidate[1])
            candidate = next(ranges, None)
        if end < start or (furthest_end < end and not _disk_has_range(url, start, end, identity)):
            return table.starts[i]
    return table.duration


async def _track_coverage(url: str, position: float, user: str) -> float | None:
    table = manifest.segment_table_for(url)
    if table is None:
        return None
    first = table.index_at(position)
    if first is None:
        return 0.0

    identity = stream_owner.fetcher_for(url, user).cache_identity
    memory_ranges = cache.memory_cache.cached_ranges(url, identity)
    end = await asyncio.to_thread(_cached_end, table, first, url, identity, memory_ranges)
    return max(0.0, end - position)


async def buffered_ahead(
    tracks: Sequence[str], position: float, user: str,
) -> float | None:
    # Playback can only continue as far as both selected tracks have bytes.
    coverages = await asyncio.gather(*(_track_coverage(url, position, user) for url in tracks))
    if any(coverage is None for coverage in coverages):
        return None
    return min(coverage for coverage in coverages if coverage is not None)
