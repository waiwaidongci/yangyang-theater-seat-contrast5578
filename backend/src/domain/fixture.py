"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    zone = (i * 7) % 4
    decay = rng.uniform(0.7, 2.25)
    clarity = 13.1 - zone * 2.7 - (1.8 + 0.35 * zone) * decay + rng.normal(0.0, 0.58)
    return {"seat_zone": ("front", "center", "rear", "balcony")[zone], "decay_s": decay, "clarity_db": clarity}


def sample_rows():
    rng = np.random.default_rng(757)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"theater-se-{i + 1:03d}", **values})
    return rows


def next_stop_rows(seed: int = 17):
    """Representative "next stop" handoff batch.

    The rear zone has a full set of probes and keeps the stronger decay slope
    (clarity steepens faster with reverberation); the side floor (balcony) has
    only four scattered probes, so its standalone slope is high variance.  The
    batch exists to exercise the selected pooled calibration and the per-zone
    error-bar checklist; it follows the same deterministic generative law as
    :func:`sample_rows`.
    """
    rng = np.random.default_rng(seed)
    # (zone, point count, decay support) -- rear is ready to hand over, balcony
    # is the sparse scattered side-floor arrival.
    plan = (
        ("front", 42, (0.7, 2.25)),
        ("center", 38, (0.7, 2.25)),
        ("rear", 30, (0.7, 2.25)),
        ("balcony", 4, (0.8, 2.4)),
    )
    rows = []
    serial = 0
    for zone, count, decay_range in plan:
        zone_index = ("front", "center", "rear", "balcony").index(zone)
        for _ in range(count):
            serial += 1
            decay = rng.uniform(*decay_range)
            clarity = (13.1 - zone_index * 2.7
                       - (1.8 + 0.35 * zone_index) * decay
                       + rng.normal(0.0, 0.58))
            rows.append({
                "id": f"next-stop-{serial:03d}",
                "seat_zone": zone,
                "decay_s": round(float(decay), 4),
                "clarity_db": round(float(clarity), 4),
            })
    return rows

