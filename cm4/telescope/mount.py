"""Modèle de monture équatoriale à fourche.

Deux couches distinctes, volontairement séparées :

1. `MountGeometry` : conversion degrés ↔ micro-pas, offsets Home, butées.
   C'est la couche partagée avec le firmware (docs/protocole-uart.md §6).
2. `PointingModel` : relation entre la position mécanique et le ciel réel.
   Le référencement Home seul ne donne pas l'orientation vraie (cahier des
   charges §6.5) : les étoiles d'alignement estiment les écarts.

Convention d'angle horaire : degrés dans [0, 360), croissant vers l'ouest.
Les calculs internes se font dans (-180, 180] pour rester continus.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .astronomy import wrap180
from .config import MountConfig


@dataclass(frozen=True, slots=True)
class AxisLimits:
    min_steps: int
    max_steps: int

    def contains(self, steps: int) -> bool:
        return self.min_steps <= steps <= self.max_steps


class MountGeometry:
    def __init__(self, config: MountConfig) -> None:
        self.config = config

    # -- AD ------------------------------------------------------------
    def ad_deg_to_steps(self, deg: float) -> int:
        axis = self.config.ad
        return int(round((deg + axis.home_offset_deg) * axis.steps_per_deg))

    def ad_steps_to_deg(self, steps: int) -> float:
        axis = self.config.ad
        return steps / axis.steps_per_deg - axis.home_offset_deg

    # -- DEC -----------------------------------------------------------
    def dec_deg_to_steps(self, deg: float) -> int:
        axis = self.config.dec
        return int(round((deg + axis.home_offset_deg) * axis.steps_per_deg))

    def dec_steps_to_deg(self, steps: int) -> float:
        axis = self.config.dec
        return steps / axis.steps_per_deg - axis.home_offset_deg

    # -- ensemble ------------------------------------------------------
    def mech_to_steps(self, ha_deg: float, dec_deg: float) -> tuple[int, int]:
        return self.ad_deg_to_steps(ha_deg), self.dec_deg_to_steps(dec_deg)

    def steps_to_mech(self, ad_steps: int, dec_steps: int) -> tuple[float, float]:
        return self.ad_steps_to_deg(ad_steps), self.dec_steps_to_deg(dec_steps)

    def ad_limits(self) -> AxisLimits:
        axis = self.config.ad
        return AxisLimits(
            min(self.ad_deg_to_steps(axis.min_deg), self.ad_deg_to_steps(axis.max_deg)),
            max(self.ad_deg_to_steps(axis.min_deg), self.ad_deg_to_steps(axis.max_deg)),
        )

    def dec_limits(self) -> AxisLimits:
        axis = self.config.dec
        return AxisLimits(
            min(self.dec_deg_to_steps(axis.min_deg), self.dec_deg_to_steps(axis.max_deg)),
            max(self.dec_deg_to_steps(axis.min_deg), self.dec_deg_to_steps(axis.max_deg)),
        )

    def limits_ok(self, ha_deg: float, dec_deg: float) -> tuple[bool, str]:
        ad = self.ad_limits()
        dec = self.dec_limits()
        ad_steps = self.ad_deg_to_steps(ha_deg)
        dec_steps = self.dec_deg_to_steps(dec_deg)
        if not ad.contains(ad_steps):
            return False, "Position AD hors limites mécaniques."
        if not dec.contains(dec_steps):
            return False, "Position DEC hors limites mécaniques."
        return True, ""

    def slew_duration_s(self, from_steps: tuple[int, int], to_steps: tuple[int, int]) -> float:
        """Estimation de durée pour un profil trapézoïdal par axe (le plus lent)."""
        longest = 0.0
        for (a0, a1), axis in zip(
            zip(from_steps, to_steps), (self.config.ad, self.config.dec)
        ):
            distance = abs(a1 - a0)
            vmax = max(1, axis.max_rate_steps_s)
            accel = max(1, axis.accel_steps_s2)
            if distance == 0:
                continue
            if distance >= vmax * vmax / accel:
                longest = max(longest, distance / vmax + vmax / accel)
            else:
                longest = max(longest, 2.0 * math.sqrt(distance / accel))
        return longest


# ----------------------------------------------------------------------
# Modèle de pointage
# ----------------------------------------------------------------------
PARAM_NAMES = ("A", "B", "C", "D", "E", "F")

# Paramètres actifs selon le nombre d'étoiles d'alignement utilisées.
#   1 étoile  : offsets d'index (A, D)
#   2 étoiles : + composantes de mise en station en ascension droite et en
#               déclinaison (B, E)
#   3 étoiles : les six paramètres (erreur de cone incluse)
ACTIVE_PARAMS = {
    1: (0, 3),
    2: (0, 1, 3, 4),
    3: (0, 1, 2, 3, 4, 5),
}

TAN_CLAMP = 6.0


@dataclass(frozen=True, slots=True)
class Measurement:
    ha_true_deg: float
    dec_true_deg: float
    ha_mech_deg: float
    dec_mech_deg: float


class PointingModel:
    """Écarts de pointage :

        ΔHA  = A + (B·sin H + C·cos H)·tan δ
        ΔDEC = D + E·cos H + F·sin H

    avec H l'angle horaire vrai. Ces formes correspondent aux défauts
    dominants d'une fourche équatoriale : erreur d'index sur les deux axes,
    décalage de l'axe polaire (azimut et hauteur) et erreur de cone.
    La monture étant supposée sans encodeur, la position mécanique est
    toujours une position commandée, jamais mesurée.
    """

    __slots__ = ("params", "n_stars", "rms_arcsec")

    def __init__(
        self,
        params: np.ndarray | None = None,
        n_stars: int = 0,
        rms_arcsec: float = float("inf"),
    ) -> None:
        self.params = (
            np.zeros(6, dtype=float)
            if params is None
            else np.asarray(params, dtype=float).reshape(6)
        )
        self.n_stars = n_stars
        self.rms_arcsec = rms_arcsec

    # -- équations -----------------------------------------------------
    def delta(self, ha_deg: float, dec_deg: float) -> tuple[float, float]:
        a, b, c, d, e, f = self.params
        h = math.radians(ha_deg)
        t = math.tan(math.radians(max(-89.0, min(89.0, dec_deg))))
        t = max(-TAN_CLAMP, min(TAN_CLAMP, t))
        dha = a + (b * math.sin(h) + c * math.cos(h)) * t
        ddec = d + e * math.cos(h) + f * math.sin(h)
        return dha, ddec

    def true_to_mech(self, ha_deg: float, dec_deg: float) -> tuple[float, float]:
        dha, ddec = self.delta(ha_deg, dec_deg)
        return wrap180(ha_deg - dha), dec_deg - ddec

    def mech_to_true(self, ha_mech_deg: float, dec_mech_deg: float) -> tuple[float, float]:
        """Inverse par points fixes : l'écart est petit (< 1°), 4 itérations
        suffisent largement (convergence quadratique)."""
        ha = ha_mech_deg
        dec = dec_mech_deg
        for _ in range(4):
            dha, ddec = self.delta(ha, dec)
            ha = wrap180(ha_mech_deg + dha)
            dec = max(-90.0, min(90.0, dec_mech_deg + ddec))
        return ha, dec

    # -- estimation ----------------------------------------------------
    def fit(self, measurements: list[Measurement], n_stars: int) -> float:
        if not measurements:
            raise ValueError("aucune mesure d'alignement")
        active = ACTIVE_PARAMS.get(max(1, min(3, n_stars)), ACTIVE_PARAMS[3])
        rows: list[list[float]] = []
        targets: list[float] = []
        for m in measurements:
            h = math.radians(m.ha_true_deg)
            tan_dec = max(
                -TAN_CLAMP,
                min(TAN_CLAMP, math.tan(math.radians(max(-89.0, min(89.0, m.dec_true_deg))))),
            )
            dha = wrap180(m.ha_true_deg - m.ha_mech_deg)
            ddec = m.dec_true_deg - m.dec_mech_deg
            row_ha = [
                1.0,
                math.sin(h) * tan_dec,
                math.cos(h) * tan_dec,
                0.0,
                0.0,
                0.0,
            ]
            row_dec = [0.0, 0.0, 0.0, 1.0, math.cos(h), math.sin(h)]
            rows.append(row_ha)
            targets.append(dha)
            rows.append(row_dec)
            targets.append(ddec)

        matrix = np.asarray(rows, dtype=float)
        vector = np.asarray(targets, dtype=float)

        params = np.zeros(6, dtype=float)
        if len(measurements) * 2 >= len(active):
            solution, *_ = np.linalg.lstsq(matrix[:, list(active)], vector, rcond=None)
            for index, value in zip(active, solution):
                params[index] = float(value)
        else:  # moins d'équations que d'inconnues : pas d'estimation possible
            for index in active:
                params[index] = 0.0

        self.params = params
        self.n_stars = n_stars
        residuals = matrix @ params - vector
        self.rms_arcsec = float(np.sqrt(np.mean(residuals**2)) * 3600.0)
        return self.rms_arcsec

    # -- sérialisation -------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "params": [float(v) for v in self.params],
            "n_stars": self.n_stars,
            "rms_arcsec": None if math.isinf(self.rms_arcsec) else float(self.rms_arcsec),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "PointingModel":
        return cls(
            np.asarray(data.get("params", [0.0] * 6), dtype=float),
            int(data.get("n_stars", 0)),
            float(data.get("rms_arcsec") or 0.0),
        )

    def copy(self) -> "PointingModel":
        return PointingModel(self.params.copy(), self.n_stars, self.rms_arcsec)

    @property
    def is_aligned(self) -> bool:
        return self.n_stars > 0
