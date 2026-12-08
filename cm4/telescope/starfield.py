"""Champ d'étoiles de synthèse pour la simulation.

Les étoiles ne sont pas tirées au hasard à chaque image : elles sont une
fonction déterministe de la position **absolue** dans le ciel (cellules de
grille hachées). La caméra et le solveur voient donc le même champ, chacun
autour d'un pointage différent — ce qui rend la mesure d'écart de pointage
réellement mesurée et non pas recopiée de la vérité terrain.

Densité : 3000 étoiles/deg² jusqu'à la magnitude 15, cohérent avec un
Newton de 200 mm à 0,154 "/px et une pose de quelques secondes.
"""

from __future__ import annotations

import zlib

import numpy as np

CELL_DEG = 0.2
STARS_PER_CELL = 120  # 120 / 0.2² = 3000 étoiles par degré carré
MAG_MIN = 5.0
MAG_MAX = 15.2


def _cell_stars(i: int, j: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    seed = zlib.crc32(f"{i}/{j}".encode())
    rng = np.random.default_rng(seed)
    ra = (i * CELL_DEG + rng.random(STARS_PER_CELL) * CELL_DEG) % 360.0
    dec = j * CELL_DEG + rng.random(STARS_PER_CELL) * CELL_DEG
    # distribution grossièrement réaliste : beaucoup de faibles, peu de brillantes
    mag = MAG_MIN + (MAG_MAX - MAG_MIN) * rng.random(STARS_PER_CELL) ** 0.35
    ok = np.abs(dec) <= 90.0
    return ra[ok], dec[ok], mag[ok]


def stars_in_box(
    center_ra_deg: float, center_dec_deg: float, width_deg: float, height_deg: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Étoiles (ra, dec, mag) dans une boîte centrée sur (ra, dec)."""
    half_w = max(width_deg, 0.05) / 2.0
    half_h = max(height_deg, 0.05) / 2.0
    ra_lo = center_ra_deg - half_w / max(0.02, np.cos(np.radians(center_dec_deg)))
    ra_hi = center_ra_deg + half_w / max(0.02, np.cos(np.radians(center_dec_deg)))
    dec_lo = center_dec_deg - half_h
    dec_hi = center_dec_deg + half_h

    i_lo = int(np.floor(ra_lo / CELL_DEG)) - 1
    i_hi = int(np.ceil(ra_hi / CELL_DEG)) + 1
    j_lo = max(-450, int(np.floor(dec_lo / CELL_DEG)) - 1)
    j_hi = min(450, int(np.ceil(dec_hi / CELL_DEG)) + 1)

    ras: list[np.ndarray] = []
    decs: list[np.ndarray] = []
    mags: list[np.ndarray] = []
    for i in range(i_lo, i_hi + 1):
        for j in range(j_lo, j_hi + 1):
            ra, dec, mag = _cell_stars(i, j)
            if ra.size:
                ras.append(ra)
                decs.append(dec)
                mags.append(mag)
    if not ras:
        empty = np.empty(0, dtype=float)
        return empty, empty, empty

    ra_all = np.concatenate(ras)
    dec_all = np.concatenate(decs)
    mag_all = np.concatenate(mags)

    if ra_lo < 0 or ra_hi >= 360:
        ra_mask = (ra_all >= ra_lo % 360) | (ra_all <= ra_hi % 360)
    else:
        ra_mask = (ra_all >= ra_lo) & (ra_all <= ra_hi)
    mask = ra_mask & (dec_all >= dec_lo) & (dec_all <= dec_hi)
    return ra_all[mask], dec_all[mask], mag_all[mask]
