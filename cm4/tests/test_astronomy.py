"""Vérifications du calcul astronomique (lot 4)."""

from __future__ import annotations

import astropy.units as u
import numpy as np
import pytest
from astropy.time import Time

from telescope import astronomy
from telescope.astronomy import Observer
from telescope.catalog import Catalog
from telescope.config import OpticsConfig

OBSERVER = Observer(45.0, 5.0, 300.0)


def test_julian_date_reference():
    assert astronomy.julian_date(Time("2000-01-01T12:00:00", scale="utc")) == pytest.approx(
        2451545.0, abs=1e-6
    )


def test_sidereal_rate_is_one_turn_per_sidereal_day():
    t0 = Time("2026-06-01T22:00:00", scale="utc")
    lst0 = astronomy.sidereal_time_deg(t0, OBSERVER)
    # un jour sidéral plus tard, le temps sidéral local est le même
    lst1 = astronomy.sidereal_time_deg(t0 + 86164.0905 * u.s, OBSERVER)
    assert abs(astronomy.wrap180(lst1 - lst0)) < 0.01


def test_polaris_altitude_equals_latitude():
    """Polaris est à 0,74° du pôle : son altitude reste proche de la latitude."""
    polaris = astronomy.equatorial(2.53029, 89.26411)
    for hour in (0, 6, 12, 18):
        t = Time(f"2026-02-0{hour // 6 + 1}T{hour:02d}:00:00", scale="utc")
        alt, _az = astronomy.to_altaz(polaris, t, OBSERVER)
        assert alt == pytest.approx(OBSERVER.lat_deg, abs=1.0)


def test_sun_altitude_day_night():
    noon = Time("2026-03-20T11:20:00", scale="utc")  # midi solaire à 5° E
    midnight = Time("2026-03-20T23:20:00", scale="utc")
    alt_noon, _ = astronomy.sun_altaz(noon, OBSERVER)
    alt_midnight, _ = astronomy.sun_altaz(midnight, OBSERVER)
    assert alt_noon > 30.0
    assert alt_midnight < 0.0


def test_sun_declination_at_equinox():
    """Équinoxe de mars 2026 (~14 h 46 UTC) : déclinaison quasi nulle."""
    t = Time("2026-03-20T14:46:00", scale="utc")
    _ra, dec = astronomy.apparent_radec(astronomy.sun_coord(t, OBSERVER), t)
    assert dec == pytest.approx(0.0, abs=0.3)


def test_sidereal_time_matches_astropy():
    """LST via erfa : même modèle IAU 2006 qu'astropy, au centième de seconde."""
    for iso in (
        "2026-01-15T22:00:00",
        "2026-07-01T03:30:00",
        "2025-03-20T12:00:00",
        "2026-09-15T21:10:00",
    ):
        t = Time(iso, scale="utc")
        reference = float(
            t.sidereal_time("apparent", OBSERVER.location).to_value(u.deg)
        )
        assert astronomy.sidereal_time_deg(t, OBSERVER) == pytest.approx(
            reference, abs=1e-5
        )


def test_altaz_from_ha_matches_astropy():
    """La forme fermée doit égaler `to_altaz` quand elle reçoit l'HA vrai.

    L'entrée est l'angle horaire de rotation terrestre (`local_era_deg` − AD
    CIRS) : avec le temps sidéral apparent, l'équation des origines
    introduirait ~0,3° d'erreur.
    """
    t = Time("2026-01-15T22:00:00", scale="utc")
    era = astronomy.local_era_deg(t, OBSERVER)
    worst = 0.0
    for ra in (0.0, 80.0, 200.0, 300.0):
        for dec in (-40.0, 0.0, 20.0, 70.0):
            coord = astronomy.equatorial(ra, dec)
            alt_ref, az_ref = astronomy.to_altaz(coord, t, OBSERVER)
            ra_app, dec_app = astronomy.apparent_radec(coord, t)
            ha = astronomy.wrap180(era - ra_app)
            alt, az = astronomy.altaz_from_ha(ha, dec_app, OBSERVER.lat_deg)
            worst = max(
                worst,
                abs(alt - alt_ref),
                abs(astronomy.wrap180(az - az_ref)),
            )
    assert worst < 0.002  # 7", très en-dessous de l'affichage au dixième


def test_horizon_crossing_returns_none_when_circumpolar():
    """Polaris ne se couche jamais sous 5° de latitude 45° N."""
    ra_app, dec_app = astronomy.apparent_radec(
        astronomy.equatorial(2.53029, 89.26411), Time("2026-02-01T22:00:00", scale="utc")
    )
    t = Time("2026-02-01T22:00:00", scale="utc")
    ha = astronomy.wrap180(astronomy.local_era_deg(t, OBSERVER) - ra_app)
    assert (
        astronomy.next_horizon_crossing_minutes(
            ha, dec_app, OBSERVER.lat_deg, 5.0
        )
        is None
    )


def test_horizon_crossing_lands_at_threshold_altitude():
    """Le coucher prédit doit être à l'altitude seuil, vérifié par astropy."""
    t = Time("2026-02-01T19:00:00", scale="utc")
    found = None
    for ra in (0.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0):
        coord = astronomy.equatorial(ra, 0.0)
        ra_app, dec_app = astronomy.apparent_radec(coord, t)
        ha = astronomy.wrap180(astronomy.local_era_deg(t, OBSERVER) - ra_app)
        minutes = astronomy.next_horizon_crossing_minutes(
            ha, dec_app, OBSERVER.lat_deg, 5.0
        )
        if minutes is not None and 0 < minutes < 24 * 60:
            found = (coord, minutes)
            break
    assert found is not None, "aucun objet levant trouvé pour le test"
    coord, minutes = found
    alt_at, _az = astronomy.to_altaz(coord, t + minutes * u.min, OBSERVER)
    assert alt_at == pytest.approx(5.0, abs=0.05)


def test_sun_apparent_position_matches_ephemeris():
    """L'AD apparente du Soleil doit correspondre à sa position réelle.

    1er mars 2026, 10 h TU : le Soleil est à ~22h47m d'ascension droite et
    ~-7,5° de déclinaison (vérification indépendante du calcul interne).
    """
    t = Time("2026-03-01T10:00:00", scale="utc")
    pos = astronomy.sun_pos(t, OBSERVER)
    assert pos.ra == pytest.approx(342.0, abs=0.5)
    assert pos.dec == pytest.approx(-7.5, abs=0.3)
    # et son angle horaire correspond à une matinée (Soleil à l'est)
    ha = astronomy.hour_angle_from_pos(pos, t, OBSERVER)
    assert 320.0 < ha < 345.0


def test_hour_angle_increases_westward():
    t = Time("2026-02-01T22:00:00", scale="utc")
    lst = astronomy.sidereal_time_deg(t, OBSERVER)
    east = astronomy.equatorial((lst + 20) % 360, 10.0)
    west = astronomy.equatorial((lst - 20) % 360, 10.0)
    ha_east = astronomy.hour_angle_deg(east, t, OBSERVER)
    ha_west = astronomy.hour_angle_deg(west, t, OBSERVER)
    # l'angle horaire est calculé sur l'ascension droite *apparente* : l'écart
    # de 0,03° avec l'angle géométrique est la nutation/aberration du jour
    assert ha_east == pytest.approx(340.0, abs=0.1)
    assert ha_west == pytest.approx(20.0, abs=0.1)


def test_catalog_contains_real_objects():
    catalog = Catalog()
    assert len(catalog) > 300
    m42 = catalog.get("M42")
    assert m42 is not None
    assert m42.ra == pytest.approx(83.8187, abs=0.01)
    assert m42.dec == pytest.approx(-5.3897, abs=0.01)
    # recherche tolérante aux accents et à la casse
    results = catalog.search("nebuleuse")
    assert isinstance(results, list)
    assert catalog.search("m31")[0].id == "M031"


def test_planets_are_computed_for_requested_date():
    catalog = Catalog()
    jupiter = catalog.get("JUPITER")
    assert jupiter is not None and jupiter.is_dynamic
    t1 = Time("2026-01-01T00:00:00", scale="utc")
    t2 = Time("2026-06-01T00:00:00", scale="utc")
    c1 = catalog.coord(jupiter, t1, OBSERVER)
    c2 = catalog.coord(jupiter, t2, OBSERVER)
    pos1 = astronomy.apparent(c1, t1)
    pos2 = astronomy.apparent(c2, t2)
    # Jupiter est dans les Gémeaux/Cancer début 2026 : déplacement lent mais
    # réel entre janvier et juin (IMCCE : AD ~7h30m, déc ~+22°)
    assert astronomy.separation(pos1, pos2) > 1.0
    assert pos1.ra == pytest.approx(112.8, abs=1.0)
    assert pos1.dec == pytest.approx(22.0, abs=0.5)
    assert abs(pos2.dec) < 28.0


def test_plate_scale_and_field():
    optics = OpticsConfig()
    assert optics.plate_scale_arcsec_px == pytest.approx(0.154, abs=0.002)
    assert optics.fov_width_deg == pytest.approx(0.140, abs=0.005)
