"""Single source of truth for China Railway train-class prefixes and timetable transitions."""

NOV25_TRANSITION = '20261125'
DEC28_TRANSITION = '20261228'


def compact_date(value=''):
    """Normalize YYYY-MM-DD or YYYYMMDD date strings to compact YYYYMMDD."""
    return str(value or '').replace('-', '')


def conventional_prefixes(first_service_day=''):
    """Conventional locomotive-hauled prefixes for the given service epoch."""
    day = compact_date(first_service_day)
    if day < NOV25_TRANSITION:
        return frozenset('KTZ0123456789')
    return frozenset('ZNV')


def emu_prefixes(first_service_day=''):
    """High-speed / EMU prefixes for the given service epoch.

    From 2026-12-28 (Q1 2027 timetable), China Railway repurposes T (高T, 300 km/h)
    and K (高K, 200-250 km/h) for high-speed EMU services alongside G/D/C.
    """
    if compact_date(first_service_day) >= DEC28_TRANSITION:
        return frozenset('GTKDC')
    return frozenset('GDC')


def fast_prefixes(first_service_day=''):
    """EMU plus suburban S-train prefixes eligible for fast-line routing."""
    return emu_prefixes(first_service_day) | frozenset('S')


def is_emu_train_number(number, first_service_day=''):
    """Return True if the train number is an EMU class under its service epoch."""
    lead = str(number or '')[:1].upper()
    return bool(lead) and lead in emu_prefixes(first_service_day)


def is_fast_train_number(number, first_service_day=''):
    """Return True if the train uses EMU/fast motion kinetics (G/D/C, plus T/K from Dec 28)."""
    return is_emu_train_number(number, first_service_day)


def plausible_leg_average_kmh(number, first_service_day='', is_ordinary=False):
    """Physical station-to-station average speed ceiling used to reject 2x route detours.

    China Railway conventional loco-hauled services top out at 160 km/h (Z/N/legacy T,
    fastest real nonstop legs ~144 km/h) or 120 km/h (V/legacy K/numeric, real legs
    <=128 km/h). Keeping a tight per-tier average cap stops inferred/basemap routing
    from accepting 2x detours while never blocking genuine schedules.
    """
    lead = str(number or '')[:1].upper()
    if lead and lead in emu_prefixes(first_service_day):
        return 350.0
    if is_ordinary or (lead and lead in conventional_prefixes(first_service_day)):
        if lead in ('Z', 'N', 'T', 'Y'):
            return 150.0
        return 132.0
    return 200.0


def normalize_train_tier(train_class):
    """Map legacy or canonical tier names to 'hsr_strict', 'mixed_emu', or 'conv'."""
    if train_class in ('hsr', 'hsr_strict'):
        return 'hsr_strict'
    if train_class == 'mixed_emu':
        return 'mixed_emu'
    return 'conv'


def classify_train_tier(trip_id, number, high_speed, ordinary, first_day=''):
    """Three-tier OSM rail-class assignment reusing departure_paths authority sets.

    - 'hsr_strict': G, post-12/28 高T/高K, and 200+ km/h D/C in high_speed_trips(db).
    - 'mixed_emu': 160 km/h CR200J D/C excluded from high_speed_trips + suburban S.
    - 'conv': pre-12/28 legacy T/K, Z/N/V, numeric and Y tourist trains.
    """
    if trip_id in high_speed:
        return 'hsr_strict'
    if trip_id in ordinary:
        return 'conv'
    lead = str(number or '')[:1].upper()
    if lead in ('D', 'C', 'S'):
        return 'mixed_emu'
    if is_fast_train_number(number, first_day):
        return 'hsr_strict'
    return 'conv'


def trip_first_days(db):
    """Return {trip_id: min_service_date} for all trips when the dates table exists."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dates'").fetchone():
        return {}
    return dict(db.execute("""
        SELECT trips.id, first_day FROM trips JOIN (
            SELECT service, min(date) AS first_day FROM dates WHERE kind=1 GROUP BY service
        ) AS calendars ON trips.service=calendars.service
    """))
