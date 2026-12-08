"""Protections logicielles (cahier des charges §10).

Deux contrôles sont systématiquement appliqués avant **tout** mouvement,
automatique ou non :

1. `check_target` : cible au-dessus de l'horizon et hors de la zone
   d'exclusion solaire, avec une marge d'incertitude de pointage.
2. `check_slew_path` : aucun point du trajet mécanique ne traverse la zone
   d'exclusion solaire, ni ne sort des limites d'altitude.

Toutes les comparaisons angulaires portent sur des positions **apparentes**
(`astronomy.SkyPos`), pas sur des coordonnées de frames différents : mélanger
ICRS (catalogues) et GCRS (corps du système solaire) donne des écarts faux.

La protection solaire ne rend pas sûre l'observation directe du Soleil :
c'est un refus de pointage, pas un équipement d'observation solaire.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.time import Time

from . import astronomy
from .astronomy import Observer, SkyPos
from .config import SafetyConfig
from .mount import MountGeometry, PointingModel


@dataclass(frozen=True, slots=True)
class Verdict:
    allowed: bool
    code: str | None = None
    message: str = ""

    def as_error(self) -> dict:
        return {"code": self.code or "INTERNAL", "message": self.message}


OK = Verdict(True)


def check_target(
    coord: SkyCoord,
    t: Time,
    observer: Observer,
    limits: SafetyConfig,
    sun: SkyPos | None = None,
) -> Verdict:
    alt, _az = astronomy.to_altaz(coord, t, observer)
    if alt < limits.min_altitude_deg:
        return Verdict(
            False,
            "UNAVAILABLE_TARGET",
            f"Cible sous l'horizon (altitude {alt:.1f}°, minimum "
            f"{limits.min_altitude_deg:.1f}°).",
        )

    sun_pos = sun or astronomy.sun_pos(t, observer)
    target_pos = astronomy.apparent(coord, t)
    separation = astronomy.separation(target_pos, sun_pos)
    margin = limits.sun_exclusion_deg + limits.pointing_uncertainty_deg
    if separation < margin:
        return Verdict(
            False,
            "SUN_EXCLUSION",
            f"Pointage interdit : le Soleil est à {separation:.1f}° (zone "
            f"d'exclusion {limits.sun_exclusion_deg:.0f}° + marge "
            f"{limits.pointing_uncertainty_deg:.1f}°).",
        )
    return OK


def check_axis_limits(
    geometry: MountGeometry, ha_mech_deg: float, dec_mech_deg: float
) -> Verdict:
    ok, message = geometry.limits_ok(ha_mech_deg, dec_mech_deg)
    if ok:
        return OK
    return Verdict(False, "LIMIT", message)


def check_slew_path(
    geometry: MountGeometry,
    model: PointingModel,
    observer: Observer,
    t: Time,
    limits: SafetyConfig,
    from_mech: tuple[float, float],
    to_mech: tuple[float, float],
    sun: SkyPos | None = None,
    slew_duration_s: float = 0.0,
) -> Verdict:
    """Vérifie le trajet mécanique, pas seulement la cible.

    Un déplacement peut traverser le Soleil même si la cible est à l'opposé :
    la vérification se fait donc sur des points intermédiaires, et à l'heure
    estimée de passage (la rotation terrestre déplace le Soleil de 0,25° par
    minute de déplacement).
    """
    sun_pos = sun or astronomy.sun_pos(t, observer)
    margin_deg = limits.sun_exclusion_deg + limits.pointing_uncertainty_deg
    samples = max(2, limits.max_slew_samples)

    ha_from, dec_from = from_mech
    ha_to, dec_to = to_mech
    delta_ha = astronomy.wrap180(ha_to - ha_from)

    for index in range(samples + 1):
        fraction = index / samples
        ha_mech = ha_from + delta_ha * fraction
        dec_mech = dec_from + (dec_to - dec_from) * fraction
        limit_verdict = check_axis_limits(geometry, ha_mech, dec_mech)
        if not limit_verdict.allowed:
            return limit_verdict

        ha_true, dec_true = model.mech_to_true(ha_mech, dec_mech)
        sample_time = t + (slew_duration_s * fraction) / 86400.0
        lst = astronomy.sidereal_time_deg(sample_time, observer)
        pos = SkyPos((lst - ha_true) % 360.0, dec_true)
        coord = astronomy.equatorial(pos.ra, pos.dec)

        if astronomy.separation(pos, sun_pos) < margin_deg:
            return Verdict(
                False,
                "SUN_EXCLUSION",
                "Déplacement refusé : le trajet passerait à "
                f"{astronomy.separation(pos, sun_pos):.1f}° du Soleil (zone "
                f"d'exclusion {margin_deg:.1f}°).",
            )

        alt, _ = astronomy.to_altaz(coord, sample_time, observer)
        if alt < 0.0:
            # Passer sous l'horizon est mécaniquement impossible sans heurter
            # le pilier ou la fourche.
            return Verdict(
                False,
                "LIMIT",
                "Déplacement refusé : le trajet passerait sous l'horizon.",
            )
    return OK


def is_sun_up(t: Time, observer: Observer) -> bool:
    alt, _ = astronomy.sun_altaz(t, observer)
    return alt > 0.0


def angular_distance_arcsec(a: SkyPos, b: SkyPos) -> float:
    return astronomy.separation(a, b) * 3600.0


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def mean_angle_deg(angles: np.ndarray) -> float:
    radians = np.radians(angles)
    return float(
        np.degrees(np.arctan2(np.sin(radians).mean(), np.cos(radians).mean())) % 360.0
    )
