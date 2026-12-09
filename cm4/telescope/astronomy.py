"""Calculs astronomiques : temps, repères, coordonnées, système solaire.

Astropy/ERFA est la référence (cahier des charges §11) : précession,
nutation, aberration, parallaxe et réfraction sont traitées par la
bibliothèque, le code métier ne fait que fixer les conventions.

Convention unique du projet :
  - les coordonnées de catalogue sont en ICRS (J2000) ;
  - le pointage utilise des positions apparentes topocentriques ;
  - l'angle horaire **du modèle de pointage et du firmware** est calculé
    depuis l'ascension droite apparente (CIRS) et le temps sidéral apparent
    (`sidereal_time_deg`), positif vers l'ouest, dans [0, 360) ;
  - l'**altitude/azimut affichés** utilisent en plus l'angle horaire de
    rotation terrestre (`local_era_deg`), qui en diffère de l'équation des
    origines (~0,3° en 2026) : c'est celui qu'attend `altaz_from_ha`.
    Les décisions de sécurité passent toujours par `to_altaz` (astropy).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

import astropy.units as u
import math

# pyerfa est une dépendance d'astropy : l'appeler directement évite la
# construction d'objets astropy sur le chemin chaud (cf. `sidereal_time_deg`).
import erfa
from astropy.coordinates import (
    CIRS,
    ICRS,
    AltAz,
    EarthLocation,
    SkyCoord,
    get_body,
    get_sun,
    solar_system_ephemeris,
)
from astropy.time import Time

SIDEREAL_RATE_DEG_S = 360.98564736629 / 86400.0
"""Vitesse de rotation sidérale, en degrés par seconde de temps solaire moyen."""

SOLAR_SYSTEM_BODIES = {
    "moon",
    "mercury",
    "venus",
    "mars",
    "jupiter",
    "saturn",
    "uranus",
    "neptune",
    "sun",
}


@dataclass(frozen=True, slots=True)
class Observer:
    lat_deg: float
    lon_deg: float
    height_m: float = 0.0

    @property
    def location(self) -> EarthLocation:
        return location_for(self)


_LOCATION_CACHE: dict[tuple[float, float, float], EarthLocation] = {}


def location_for(observer: Observer) -> EarthLocation:
    """`EarthLocation` mémoïsée par site.

    Sa construction coûte ~0,4 ms et `/api/state` la sollicite à chaque
    requête (temps sidéral, Soleil, coordonnées) : la mémoïser retire cette
    dépense de tous les chemins chauds.
    """
    key = (observer.lat_deg, observer.lon_deg, observer.height_m)
    location = _LOCATION_CACHE.get(key)
    if location is None:
        if len(_LOCATION_CACHE) > 16:
            _LOCATION_CACHE.clear()
        location = EarthLocation(
            lat=observer.lat_deg * u.deg,
            lon=observer.lon_deg * u.deg,
            height=observer.height_m * u.m,
        )
        _LOCATION_CACHE[key] = location
    return location


# ----------------------------------------------------------------------
# Temps
# ----------------------------------------------------------------------
def utc_now() -> Time:
    return Time(datetime.now(timezone.utc), scale="utc")


def parse_time(value: str | datetime | Time) -> Time:
    if isinstance(value, Time):
        return value.utc
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return Time(value.astimezone(timezone.utc), scale="utc")
    text = str(value).strip()
    if not text:
        raise ValueError("date vide")
    # astropy accepte `...Z` mais pas `+00:00` : on normalise via datetime
    try:
        parsed = datetime.fromisoformat(
            text[:-1] + "+00:00" if text.endswith("Z") else text
        )
    except ValueError:
        return Time(text, scale="utc").utc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return Time(parsed.astimezone(timezone.utc), scale="utc")


def iso_utc(t: Time) -> str:
    return t.utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def local_iso(t: Time, tz_offset_min: int) -> str:
    offset_seconds = int(tz_offset_min) * 60
    local = t.utc.to_datetime(timezone.utc).astimezone(
        timezone(timedelta(seconds=offset_seconds))
    )
    sign = "+" if offset_seconds >= 0 else "-"
    hours, minutes = divmod(abs(offset_seconds) // 60, 60)
    return local.strftime("%Y-%m-%dT%H:%M:%S") + f"{sign}{hours:02d}:{minutes:02d}"


def julian_date(t: Time) -> float:
    return float(t.jd)


# ----------------------------------------------------------------------
# Repères locaux
# ----------------------------------------------------------------------
def sidereal_time_deg(t: Time, observer: Observer) -> float:
    """Temps sidéral apparent local (LST), en degrés dans [0, 360).

    `erfa.gst06a` est exactement la fonction qu'appelle
    `Time.sidereal_time("apparent")`, mais sans la construction d'objets
    astropy : 0,1 ms au lieu de 2,2 ms. `/api/state` la sollicite à chaque
    requête (affichage, angle horaire) : c'est le poste le plus chaud du
    serveur. Résultat identique (même modèle IAU 2006).
    """
    # Temps universel 1 (rotation de la Terre) et temps terrestre (modèle),
    # tous deux en jours juliens décomposés.
    uta, utb = t.ut1.jd1, t.ut1.jd2
    tta, ttb = t.tt.jd1, t.tt.jd2
    gast = erfa.gst06a(uta, utb, tta, ttb)
    return (math.degrees(gast) + observer.lon_deg) % 360.0


def local_era_deg(t: Time, observer: Observer) -> float:
    """Angle de rotation terrestre local (ERA + longitude), en degrés.

    C'est l'angle horaire **vrai** : associé à une ascension droite CIRS, il
    donne l'altitude et l'azimut réels (`altaz_from_ha`). Le temps sidéral
    apparent, lui, est rapporté à l'équinoxe : les deux diffèrent de
    l'équation des origines (~0,3° en 2026), d'où deux fonctions distinctes.
    """
    uta, utb = t.ut1.jd1, t.ut1.jd2
    return (math.degrees(erfa.era00(uta, utb)) + observer.lon_deg) % 360.0


def equatorial(ra_deg: float, dec_deg: float) -> SkyCoord:
    return SkyCoord(ra=ra_deg * u.deg, dec=dec_deg * u.deg, frame=ICRS())


def cirs_coord(ra_deg: float, dec_deg: float, t: Time) -> SkyCoord:
    """Coordonnée apparente (CIRS) : la base attendue par `altaz_from_ha`.

    À utiliser pour vérifier ou réutiliser une position apparente sans la
    repasser par une hypothèse ICRS (qui appliquerait la précession).
    """
    return SkyCoord(
        ra=ra_deg * u.deg, dec=dec_deg * u.deg, frame=CIRS(obstime=t)
    )


def to_altaz(
    coord: SkyCoord, t: Time, observer: Observer, refraction: bool = False
) -> tuple[float, float]:
    """Altitude et azimut (degrés). Sans réfraction par défaut : c'est la
    convention de pointage de la monture."""
    frame = AltAz(
        obstime=t,
        location=observer.location,
        pressure=(1010.0 * u.hPa) if refraction else (0.0 * u.hPa),
    )
    local = coord.transform_to(frame)
    return float(local.alt.to_value(u.deg)), float(local.az.to_value(u.deg)) % 360.0


def altaz_from_ha(
    ha_deg: float, dec_deg: float, lat_deg: float
) -> tuple[float, float]:
    """Altitude et azimut (degrés, sans réfraction) depuis l'angle horaire.

    Forme fermée de la transformation horizontale, en trigonométrie pure
    (~1 µs) au lieu des ~3,5 ms de la transformée astropy.

    `ha_deg` est l'angle horaire **de rotation terrestre** :
    `local_era_deg(t, obs) − AD CIRS` (cf. `local_era_deg`). Passer un angle
    horaire calculé depuis le temps sidéral apparent introduirait l'équation
    des origines (~0,3°) : c'est cette erreur qui a été mesurée puis corrigée.
    Vérifié à ~1" de `to_altaz` (test dédié).
    """
    h = math.radians(ha_deg)
    d = math.radians(dec_deg)
    phi = math.radians(lat_deg)
    cos_d = math.cos(d)
    sin_alt = math.sin(d) * math.sin(phi) + cos_d * math.cos(phi) * math.cos(h)
    alt = math.degrees(math.asin(max(-1.0, min(1.0, sin_alt))))
    # azimut depuis le nord, croissant vers l'est
    y = -cos_d * math.sin(h)
    x = math.sin(d) * math.cos(phi) - cos_d * math.sin(phi) * math.cos(h)
    return alt, math.degrees(math.atan2(y, x)) % 360.0


class SkyPos(NamedTuple):
    """Position apparente du lieu (CIRS, degrés), seule base de comparaison.

    Comparer directement deux `SkyCoord` de frames différents est une source
    d'erreur : les corps du système solaire sortent en GCRS, les catalogues
    en ICRS, et la conversion GCRS→ICRS d'astropy 6 ne restitue pas l'AD
    attendue. On convertit donc **tout** vers les positions apparentes du
    lieu avant toute comparaison angulaire — c'est aussi ce que voit le
    télescope.
    """

    ra: float
    dec: float


def apparent(coord: SkyCoord, t: Time) -> SkyPos:
    """Position apparente (CIRS) d'une coordonnée, en degrés."""
    cirs = coord.transform_to(CIRS(obstime=t))
    return SkyPos(
        float(cirs.ra.to_value(u.deg)) % 360.0,
        float(cirs.dec.to_value(u.deg)),
    )


def apparent_radec(coord: SkyCoord, t: Time) -> tuple[float, float]:
    pos = apparent(coord, t)
    return pos.ra, pos.dec


def separation(a: SkyPos, b: SkyPos) -> float:
    """Séparation angulaire (degrés) entre deux positions apparentes."""
    d1, d2 = math.radians(a.dec), math.radians(b.dec)
    dra = math.radians(a.ra - b.ra)
    cos_sep = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(dra)
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))


def hour_angle_from_pos(pos: SkyPos, t: Time, observer: Observer) -> float:
    """Angle horaire dans [0, 360), croissant vers l'ouest."""
    return (sidereal_time_deg(t, observer) - pos.ra) % 360.0


def hour_angle_deg(coord: SkyCoord, t: Time, observer: Observer) -> float:
    return hour_angle_from_pos(apparent(coord, t), t, observer)


def wrap180(angle_deg: float) -> float:
    """Ramène un angle dans (-180, 180]."""
    return (float(angle_deg) + 180.0) % 360.0 - 180.0


# ----------------------------------------------------------------------
# Système solaire
# ----------------------------------------------------------------------
def body_coord(name: str, t: Time, observer: Observer) -> SkyCoord:
    """Position d'un corps du système solaire, topocentrique.

    Éphéméride ERFA intégrée (`builtin`) : aucune connexion Internet, ce qui
    est une exigence du cahier des charges §1.1. Précision suffisante pour
    le pointage : elle est de toute façon recadrée par plate solving.
    """
    key = name.strip().lower()
    with solar_system_ephemeris.set("builtin"):
        if key == "sun":
            # GCRS conservé tel quel : la conversion GCRS→ICRS d'astropy ne
            # restitue pas l'ascension droite attendue, et l'altitude/azimut
            # comme la position apparente se calculent directement depuis
            # GCRS (voir `apparent`).
            return SkyCoord(get_sun(t))
        if key not in SOLAR_SYSTEM_BODIES:
            raise ValueError(f"corps inconnu : {name}")
        return SkyCoord(get_body(key, t, location=observer.location))


def sun_coord(t: Time, observer: Observer) -> SkyCoord:
    return body_coord("sun", t, observer)


def sun_pos(t: Time, observer: Observer) -> SkyPos:
    return apparent(sun_coord(t, observer), t)


def sun_altaz(t: Time, observer: Observer) -> tuple[float, float]:
    """Altitude/azimut exacts du Soleil (chemin de sécurité, sans cache)."""
    return to_altaz(sun_coord(t, observer), t, observer)


_SUN_ALTAZ_CACHE: dict[tuple[float, float, float, int], tuple[float, float]] = {}


def sun_altaz_cached(
    t: Time, observer: Observer, bucket_s: int = 5
) -> tuple[float, float]:
    """Position du Soleil mutualisée sur `bucket_s` secondes (affichage).

    Le Soleil parcourt 0,04° en 10 s : mutualiser quelques secondes ne change
    rien au bandeau de sécurité. Les décisions de sûreté (`check_target`,
    `check_slew_path`) utilisent `sun_pos`/`sun_altaz`, jamais cette version.
    """
    key = (
        round(observer.lat_deg, 4),
        round(observer.lon_deg, 4),
        round(observer.height_m, 1),
        int(t.unix // bucket_s),
    )
    cached = _SUN_ALTAZ_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_SUN_ALTAZ_CACHE) > 256:
        _SUN_ALTAZ_CACHE.clear()
    value = sun_altaz(t, observer)
    _SUN_ALTAZ_CACHE[key] = value
    return value


# ----------------------------------------------------------------------
# Coucher (champ « sous l'horizon dans »)
# ----------------------------------------------------------------------
def next_horizon_crossing_minutes(
    ha_deg: float, dec_deg: float, lat_deg: float, threshold_deg: float
) -> float | None:
    """Minutes avant que l'altitude passe sous `threshold_deg`.

    Forme fermée à déclinaison constante (exacte sur une nuit) : le coucher
    vérifie `cos H = (sin h0 − sin δ sin φ) / (cos δ cos φ)`, avec `H` l'angle
    horaire de rotation terrestre (`local_era_deg(t, obs) − AD CIRS`).
    `None` si l'objet est déjà sous le seuil ou s'il ne le franchit jamais
    (circompolaire). Coût ~5 µs, contre ~37 ms pour une série de 289
    altitudes astropy : c'est ce qui rend `/api/state` régulier.
    """
    d = math.radians(dec_deg)
    phi = math.radians(lat_deg)
    denom = math.cos(d) * math.cos(phi)
    if abs(denom) < 1e-9:
        return None
    ha = math.radians(ha_deg)
    sin_alt = math.sin(d) * math.sin(phi) + math.cos(d) * math.cos(phi) * math.cos(ha)
    if math.degrees(math.asin(max(-1.0, min(1.0, sin_alt)))) <= threshold_deg:
        return None
    cos_h = (math.sin(math.radians(threshold_deg)) - math.sin(d) * math.sin(phi)) / denom
    if not -1.0 <= cos_h <= 1.0:
        return None
    crossing = math.degrees(math.acos(cos_h))  # passage à l'ouest
    delta = (crossing - ha_deg) % 360.0
    return delta / (SIDEREAL_RATE_DEG_S * 60.0)


def next_rising_minutes(
    ha_deg: float, dec_deg: float, lat_deg: float, threshold_deg: float
) -> float | None:
    """Minutes avant que l'altitude repasse au-dessus de `threshold_deg`.

    Même forme fermée que `next_horizon_crossing_minutes`, mais le passage
    cherché est celui de l'est (lever). `None` si l'objet est déjà au-dessus
    du seuil ou s'il ne se lève jamais (zone polaire).
    """
    d = math.radians(dec_deg)
    phi = math.radians(lat_deg)
    denom = math.cos(d) * math.cos(phi)
    if abs(denom) < 1e-9:
        return None
    ha = math.radians(ha_deg)
    sin_alt = math.sin(d) * math.sin(phi) + math.cos(d) * math.cos(phi) * math.cos(ha)
    if math.degrees(math.asin(max(-1.0, min(1.0, sin_alt)))) >= threshold_deg:
        return None
    cos_h = (math.sin(math.radians(threshold_deg)) - math.sin(d) * math.sin(phi)) / denom
    if not -1.0 <= cos_h <= 1.0:
        return None
    rising = -math.degrees(math.acos(cos_h))  # passage à l'est
    delta = (rising - ha_deg) % 360.0
    return delta / (SIDEREAL_RATE_DEG_S * 60.0)


def next_sunrise_minutes(
    t: Time, observer: Observer, threshold_deg: float = 0.0
) -> float | None:
    """Minutes avant que le Soleil dépasse `threshold_deg` (0° = lever).

    La déclinaison solaire varie de moins de 0,2° en quelques heures : la
    forme fermée à déclinaison constante reste exacte à la minute près, ce
    qui suffit pour borner une session d'acquisition.
    """
    pos = sun_pos(t, observer)
    ha = wrap180(sidereal_time_deg(t, observer) - pos.ra)
    return next_rising_minutes(ha, pos.dec, observer.lat_deg, threshold_deg)
