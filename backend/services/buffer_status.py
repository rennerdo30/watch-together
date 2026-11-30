"""Measure contiguous cached DASH media without fetching or warming it."""

import asyncio
import json
import os
import re
from collections.abc import Sequence

from services import cache, manifest, stream_owner

# Bound the disk work per poll, including videos whose segments are very short.
MAX_SEGMENTS_PER_TRACK = 32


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


async def _track_coverage(
    url: str, position: float, user: str,
) -> tuple[float, bool] | None:
    table = manifest.segment_table_for(url)
    if table is None:
        return None
    first = table.index_at(position)
    if first is None:
        return 0.0, False

    identity = stream_owner.fetcher_for(url, user).cache_identity
    stop = min(first + MAX_SEGMENTS_PER_TRACK, len(table.offsets))
    for i in range(first, stop):
        start = table.offsets[i]
        end = start + table.sizes[i] - 1
        if not cache.memory_cache.contains_range(url, start, end, identity):
            if not await asyncio.to_thread(_disk_has_range, url, start, end, identity):
                return max(0.0, table.starts[i] - position), False

    if stop < len(table.starts):
        return max(0.0, table.starts[stop] - position), True
    return max(0.0, table.duration - position), False


async def buffered_ahead(
    tracks: Sequence[str], position: float, user: str,
) -> tuple[float | None, bool]:
    # Playback can only continue as far as both selected tracks have bytes.
    coverages = await asyncio.gather(*(_track_coverage(url, position, user) for url in tracks))
    if any(coverage is None for coverage in coverages):
        return None, False
    return min(coverage for coverage in coverages if coverage is not None)
