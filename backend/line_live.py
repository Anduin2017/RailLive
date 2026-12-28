"""Shared timetable motion-window helpers used by regional live tiles and audits."""
from bisect import bisect_left, bisect_right
from contextlib import closing
from functools import lru_cache
import sqlite3

from train_relations import TRACKS, profile

WINDOW = 300


@lru_cache(maxsize=256)
def indexed_profile(trip):
    with closing(sqlite3.connect(TRACKS.as_uri() + '?mode=ro', uri=True)) as db:
        curve, anchors = profile(db, trip)
    return curve, [k[0] for k in curve], anchors


def label_stops(calls, names, start, end, anchors=None):
    # Include the first passenger call beyond the window, even on a long nonstop leg.
    arrivals = []
    for index, (code, arrival, departure) in enumerate(calls[1:], 1):
        if arrival > start and (arrival <= departure or index == len(calls) - 1):
            item = [arrival, names[code]]
            if anchors is not None and index < len(anchors) and anchors[index] is not None:
                item.append(round(anchors[index], 2))
            arrivals.append(item)
            if arrival >= end:
                break
    return dict(arrivals=arrivals, destination=names[calls[-1][0]])


def departure_anchors(calls, anchors, start, end):
    """Last departure before the window, plus each departure within it."""
    result = []
    for (_, _, departure), at in zip(calls, anchors):
        if departure >= end:
            break
        if at is None:
            continue
        if departure <= start:
            result.clear()
        result.append([departure, at])
    return result


def carriage_path(distances, coords, first, end, lookback):
    # Beyond the motion window only trailing carriages use this geometry.
    # Keep original vertices, thinning dense stretches increasingly far behind:
    # a skipped stretch spans under one screen pixel at the scale that needs it.
    start = max(0, bisect_right(distances, distances[first] - lookback) - 1)
    previous = []
    i = first
    while i > start:
        gap = (distances[first] - distances[i]) / 128
        i = max(start, min(i - 1, bisect_left(distances, distances[i] - gap, start, i)))
        previous.append(i)
    return [[distances[k], *coords[k]] for k in (*reversed(previous), *range(first, end))]
