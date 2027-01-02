"""Shared offline helpers for reading locally supplied railway metadata snapshots."""
from collections import defaultdict
from pathlib import Path
import re

from index_rail_map import fields, packed

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / 'data/cnrail-source'
ID = re.compile('[0-9a-f]{32}')


def tile_ids():
    """Yield station IDs present in locally supplied offline vector tiles."""
    for path in sorted((ROOT / 'map/tiles').glob('*/*/*.pbf')):
        for tag, layer in fields(path.read_bytes()):
            if tag != 3:
                continue
            parts = defaultdict(list)
            for key, value in fields(layer):
                parts[key].append(value)
            if parts[1][0] not in (b'railpoi0', b'railpoi1') or b'kid' not in parts[3]:
                continue
            kid = parts[3].index(b'kid')
            values = [dict(fields(blob)).get(1, b'') for blob in parts[4]]
            for feature in parts[2]:
                attrs = iter(packed(dict(fields(feature)).get(2, b'')))
                for key, index in zip(attrs, attrs):
                    if key == kid:
                        yield values[index].decode()


def references(obj):
    """Yield referenced (kind, id) pairs from a local station or line JSON object."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('kid', 'eid') and isinstance(value, str) and ID.fullmatch(value):
                yield ('poi' if key == 'kid' else 'feature', value)
            else:
                yield from references(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from references(item)
