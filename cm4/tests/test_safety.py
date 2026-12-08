"""Protection solaire, horizon et butées (lot 9)."""

from __future__ import annotations

import pytest
from astropy.time import Time

from telescope import astronomy, safety
from telescope.astronomy import Observer
from telescope.config import MountConfig, SafetyConfig
from telescope.mount import MountGeometry, PointingModel

OBSERVER = Observer(45.0, 5.0, 300.0)
LIMITS = SafetyConfig()
GEOMETRY = MountGeometry(MountConfig())
NIGHT = Time("2026-01-15T22:00:00", scale="utc")


def test_target_below_horizon_is_refused():
    t = NIGHT
    hidden = astronomy.equatorial(
        (astronomy.sidereal_time_deg(t, OBSERVER) + 180) % 360, -60.0
    )
    verdict = safety.check_target(hidden, t, OBSERVER, LIMITS)
    assert not verdict.allowed
    assert verdict.code == "UNAVAILABLE_TARGET"


def test_sun_is_always_refused():
    t = Time("2026-06-21T12:00:00", scale="utc")
    sun = astronomy.sun_coord(t, OBSERVER)
    verdict = safety.check_target(sun, t, OBSERVER, LIMITS)
    assert not verdict.allowed
    assert verdict.code == "SUN_EXCLUSION"
    assert "Soleil" in verdict.message


def test_normal_target_is_allowed():
    t = NIGHT
    lst = astronomy.sidereal_time_deg(t, OBSERVER)
    target = astronomy.equatorial((lst + 15) % 360, 20.0)
    verdict = safety.check_target(target, t, OBSERVER, LIMITS)
    assert verdict.allowed, verdict.message


def test_exclusion_includes_pointing_margin():
    """Un objet à ~9° du Soleil est refusé avec la marge par défaut (10,5°)."""
    t = Time("2026-03-01T10:00:00", scale="utc")
    pos = astronomy.sun_pos(t, OBSERVER)
    near = astronomy.equatorial(pos.ra + 9.0, pos.dec)
    assert astronomy.separation(astronomy.apparent(near, t), pos) < 10.5
    verdict = safety.check_target(near, t, OBSERVER, LIMITS)
    assert not verdict.allowed
    assert verdict.code == "SUN_EXCLUSION"


def test_object_beyond_the_exclusion_zone_is_allowed():
    t = Time("2026-03-01T10:00:00", scale="utc")
    pos = astronomy.sun_pos(t, OBSERVER)
    far = astronomy.equatorial(pos.ra + 30.0, pos.dec)
    verdict = safety.check_target(far, t, OBSERVER, LIMITS)
    assert verdict.allowed, verdict.message


def test_axis_limits_are_enforced():
    assert safety.check_axis_limits(GEOMETRY, 170.0, 80.0).allowed
    assert safety.check_axis_limits(GEOMETRY, 181.0, 0.0).code == "LIMIT"
    assert safety.check_axis_limits(GEOMETRY, 0.0, -96.0).code == "LIMIT"


def test_slew_path_through_the_sun_is_refused():
    """Le contrôle porte sur le trajet, pas seulement sur la cible."""
    t = Time("2026-03-01T10:00:00", scale="utc")
    sun_pos = astronomy.sun_pos(t, OBSERVER)
    sun_ha = astronomy.wrap180(astronomy.hour_angle_from_pos(sun_pos, t, OBSERVER))
    sun_dec = sun_pos.dec

    model = PointingModel()
    before = (astronomy.wrap180(sun_ha + 30.0), sun_dec)
    after = (astronomy.wrap180(sun_ha - 30.0), sun_dec)
    verdict = safety.check_slew_path(
        GEOMETRY, model, OBSERVER, t, LIMITS, before, after, slew_duration_s=60.0
    )
    assert not verdict.allowed
    assert verdict.code == "SUN_EXCLUSION"


def test_slew_path_away_from_the_sun_is_allowed():
    t = NIGHT
    lst = astronomy.sidereal_time_deg(t, OBSERVER)
    model = PointingModel()
    verdict = safety.check_slew_path(
        GEOMETRY,
        model,
        OBSERVER,
        t,
        LIMITS,
        (-20.0, 10.0),
        (-10.0, 12.0),
        slew_duration_s=20.0,
    )
    # la nuit, le Soleil est sous l'horizon : le trajet est licite
    assert verdict.allowed, verdict.message


def test_slew_path_below_horizon_is_refused():
    """Passer sous l'horizon est refusé (risque de collision avec le pilier)."""
    t = NIGHT
    model = PointingModel()
    lst = astronomy.sidereal_time_deg(t, OBSERVER)
    # angle horaire 0 => méridien sud, déc -85 => très bas
    verdict = safety.check_slew_path(
        GEOMETRY, model, OBSERVER, t, LIMITS, (0.0, -60.0), (0.0, -85.0)
    )
    assert not verdict.allowed
    assert verdict.code == "LIMIT"
