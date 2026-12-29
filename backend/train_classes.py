"""Single source of truth for China Railway post-2026-12-28 train-class prefixes."""

CONVENTIONAL_PREFIXES = frozenset('ZNV')
EMU_PREFIXES = frozenset('GTKDC')
FAST_PREFIXES = EMU_PREFIXES | frozenset('S')


def conventional_prefixes():
    """Conventional locomotive-hauled prefixes (Z/N/V)."""
    return CONVENTIONAL_PREFIXES


def emu_prefixes():
    """High-speed / EMU prefixes (G, 高T, 高K, D, C)."""
    return EMU_PREFIXES


def fast_prefixes():
    """EMU plus suburban S-train prefixes eligible for fast-line routing."""
    return FAST_PREFIXES


def is_emu_train_number(number):
    """Return True if the train number is an EMU class (G/T/K/D/C)."""
    lead = str(number or '')[:1].upper()
    return bool(lead) and lead in EMU_PREFIXES


def is_fast_train_number(number):
    """Return True if the train uses EMU/fast motion kinetics (G/T/K/D/C)."""
    return is_emu_train_number(number)


def plausible_leg_average_kmh(number, is_ordinary=False):
    """Physical station-to-station average speed ceiling used to reject 2x route detours.

    China Railway conventional loco-hauled services top out at 160 km/h (Z/N/Y,
    fastest real nonstop legs ~144 km/h) or 120 km/h (V, real legs <=128 km/h).
    Keeping a tight per-tier average cap stops inferred/basemap routing from
    accepting 2x detours while never blocking genuine schedules.
    """
    lead = str(number or '')[:1].upper()
    if lead and lead in EMU_PREFIXES:
        return 350.0
    if is_ordinary or (lead and lead in CONVENTIONAL_PREFIXES) or lead == 'Y':
        if lead in ('Z', 'N', 'Y'):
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


def classify_train_tier(trip_id, number, high_speed, ordinary):
    """Three-tier OSM rail-class assignment reusing departure_paths authority sets.

    - 'hsr_strict': G, 高T, 高K, and 200+ km/h D/C in high_speed_trips(db).
    - 'mixed_emu': 160 km/h CR200J D/C excluded from high_speed_trips + suburban S.
    - 'conv': Z/N/V conventional loco-hauled and Y tourist trains.
    """
    if trip_id in high_speed:
        return 'hsr_strict'
    if trip_id in ordinary:
        return 'conv'
    lead = str(number or '')[:1].upper()
    if lead in ('D', 'C', 'S'):
        return 'mixed_emu'
    if is_fast_train_number(number):
        return 'hsr_strict'
    return 'conv'
