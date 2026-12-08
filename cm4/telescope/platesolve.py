"""Plate solving : identification du champ photographié (cahier des charges §7).

Deux solveurs derrière la même interface :

- `AstapSolver` : ASTAP en ligne de commande, sur une copie FITS de travail
  (l'original RAW10 n'est jamais touché). C'est la solution retenue pour le
  matériel ; astrometry.net reste possible en remplaçant cette classe.
- `SimulatedSolver` : appariement des centroïdes détectés avec le champ
  d'étoiles de synthèse attendu au pointage commandé, avec recherche de
  rotation grossière puis fine. Il mesure donc réellement un écart (et ne
  recopie pas la vérité terrain), ce qui permet de valider la boucle de
  correction en simulation.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .camera import RawFrame, fits_work_copy
from .config import OpticsConfig
from .starfield import stars_in_box


@dataclass
class SolveResult:
    ok: bool
    ra: float = 0.0
    dec: float = 0.0
    rotation_deg: float = 0.0
    scale_arcsec_px: float = 0.0
    stars: int = 0
    duration_s: float = 0.0
    method: str = "sim"
    error: str | None = None

    def separation_arcsec(self, ra_deg: float, dec_deg: float) -> float:
        return great_circle_arcsec(self.ra, self.dec, ra_deg, dec_deg)


def great_circle_arcsec(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    d1 = math.radians(dec1)
    d2 = math.radians(dec2)
    dra = math.radians(ra2 - ra1)
    cos_sep = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(dra)
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep)))) * 3600.0


class SimulatedSolver:
    """Solveur de la simulation, avec recherche de rotation."""

    def __init__(self, optics: OpticsConfig) -> None:
        self.optics = optics

    def solve(self, frame: RawFrame) -> SolveResult:
        started = time.monotonic()
        if frame.stars_px is None or len(frame.stars_px) < 5:
            return SolveResult(False, error="pas assez d'étoiles détectées",
                               method="sim", duration_s=time.monotonic() - started)

        scale = frame.scale_arcsec_px or self.optics.plate_scale_arcsec_px
        width, height = frame.width, frame.height
        fov_w = width * scale / 3600.0
        fov_h = height * scale / 3600.0

        detected = np.asarray(frame.stars_px, dtype=float)[:25, :2]
        # Champ de référence élargi : l'écart de pointage à mesurer peut
        # atteindre plusieurs fois le champ du capteur. On garde les étoiles
        # réellement détectables (magnitude limite de la pose) au lieu des
        # plus brillantes, sinon celles du champ réel manquent à l'appel.
        #
        # Rayon de recherche du solveur simulé : ~0,35° (le champ de
        # référence fait 5 champs de large). C'est l'équivalent du `-r`
        # passé à ASTAP pour le matériel.
        ra, dec, mag = stars_in_box(
            frame.commanded_ra, frame.commanded_dec, fov_w * 5.0, fov_h * 5.0
        )
        from .camera import SimulatedCamera

        limit_mag = SimulatedCamera.limiting_magnitude(
            frame.exposure_s, frame.gain
        ) + 0.5
        keep = np.nonzero(mag <= limit_mag)[0]
        if keep.size > 1200:
            keep = keep[np.argsort(mag[keep])[:1200]]
        if keep.size < 8:
            return SolveResult(False, error="champ de référence insuffisant",
                               method="sim", duration_s=time.monotonic() - started)
        px, py = self._project(
            ra[keep],
            dec[keep],
            frame.commanded_ra,
            frame.commanded_dec,
            width,
            height,
            scale,
        )
        predicted = np.column_stack([px, py])

        center = np.array([width / 2.0, height / 2.0])
        rotation, quality, offset = self._fit_translation_rotation(
            detected, predicted, center
        )

        if quality > 2.5:
            return SolveResult(False, error="appariement des étoiles incertain",
                               method="sim", duration_s=time.monotonic() - started)

        # `offset` est exprimé en pixels image (x vers l'est, y vers le sud) :
        # la composante verticale change de signe en déclinaison.
        offset_east_deg = offset[0] * scale / 3600.0
        offset_north_deg = -offset[1] * scale / 3600.0
        cos_dec = max(0.05, math.cos(math.radians(frame.commanded_dec)))
        ra_measured = (frame.commanded_ra + offset_east_deg / cos_dec) % 360.0
        dec_measured = max(-90.0, min(90.0, frame.commanded_dec + offset_north_deg))

        return SolveResult(
            True,
            ra=ra_measured,
            dec=dec_measured,
            rotation_deg=rotation % 360.0,
            scale_arcsec_px=scale,
            stars=int(len(detected)),
            duration_s=time.monotonic() - started,
            method="sim",
        )

    # ------------------------------------------------------------------
    def _project(
        self,
        ra: np.ndarray,
        dec: np.ndarray,
        ra0: float,
        dec0: float,
        width: int,
        height: int,
        scale: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        xi = (ra - ra0) * np.cos(np.radians(dec0)) * 3600.0 / scale
        eta = (dec - dec0) * 3600.0 / scale
        return xi + width / 2.0, height / 2.0 - eta

    @staticmethod
    def _rotate(points: np.ndarray, angle_deg: float, center: np.ndarray) -> np.ndarray:
        rad = math.radians(angle_deg)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        x = points[:, 0] - center[0]
        y = points[:, 1] - center[1]
        return np.column_stack(
            [x * cos_a - y * sin_a + center[0], x * sin_a + y * cos_a + center[1]]
        )

    def _icp(
        self,
        detected: np.ndarray,
        predicted: np.ndarray,
        center: np.ndarray,
        angle: float,
        offset: np.ndarray,
        gates: tuple[float, ...] = (60.0, 25.0, 10.0, 5.0),
    ) -> tuple[float, np.ndarray, float]:
        """Points les plus proches itérés (ICP) avec rotation rigide."""
        best_quality = float("inf")
        px = predicted[:, 0]
        py = predicted[:, 1]
        rows = np.arange(len(detected))
        for gate in gates:
            rotated = self._rotate(detected, angle, center) + offset
            dx = px[None, :] - rotated[:, None, 0]
            dy = py[None, :] - rotated[:, None, 1]
            dist2 = dx * dx + dy * dy
            nearest = dist2.argmin(axis=1)
            close = dist2[rows, nearest] < gate * gate
            if int(close.sum()) < 6:
                break
            source = rotated[close]
            target = predicted[nearest[close]]
            source_c = source - source.mean(axis=0)
            target_c = target - target.mean(axis=0)
            cross = (
                source_c[:, 0] * target_c[:, 1] - source_c[:, 1] * target_c[:, 0]
            ).sum()
            dot = float((source_c * target_c).sum())
            angle += math.degrees(math.atan2(cross, dot))
            rotated = self._rotate(detected, angle, center)[close]
            offset = target.mean(axis=0) - rotated.mean(axis=0)
            best_quality = float(
                np.median(np.sqrt(dist2[rows[close], nearest[close]]))
            )
        return angle, offset, best_quality

    # Classe de vote de translation : 120 px, soit ~18" à l'échelle du champ.
    _VOTE_BIN_PX = 120.0
    # Au-delà, aucune étoile du champ réel ne peut correspondre : on ignore
    # l'étoile plutôt que de la faire tomber dans une classe de bord.
    _VOTE_LIMIT_PX = 12_000.0
    _VOTE_OFFSET = 128
    _VOTE_STRIDE = 256

    def _translation_vote(
        self, predicted: np.ndarray, rotated: np.ndarray
    ) -> tuple[int, np.ndarray | None]:
        """Translation la plus fréquente entre les deux nuages de points.

        Équivalent du vote par `np.unique(axis=0)` mais par `np.bincount` sur
        une clé entière compacte : le tri lexicographique de 20 000 paires
        coûtait à lui seul 1,6 s par résolution, contre ~10 ms ici.
        """
        dx = predicted[None, :, 0] - rotated[:, None, 0]
        dy = predicted[None, :, 1] - rotated[:, None, 1]
        valid = (np.abs(dx) < self._VOTE_LIMIT_PX) & (
            np.abs(dy) < self._VOTE_LIMIT_PX
        )
        if not valid.any():
            return 0, None

        kx = np.rint(dx[valid] * (1.0 / self._VOTE_BIN_PX)).astype(np.int32)
        ky = np.rint(dy[valid] * (1.0 / self._VOTE_BIN_PX)).astype(np.int32)
        keys = (kx + self._VOTE_OFFSET) * self._VOTE_STRIDE + (ky + self._VOTE_OFFSET)
        counts = np.bincount(keys)
        best = int(counts.argmax())
        if counts[best] < 4:
            return 0, None

        selection = np.zeros(dx.shape, dtype=bool)
        selection[valid] = keys == best
        offset = np.median(
            np.stack([dx[selection], dy[selection]], axis=1), axis=0
        )
        return int(counts[best]), offset

    def _fit_translation_rotation(
        self,
        detected: np.ndarray,
        predicted: np.ndarray,
        center: np.ndarray,
    ) -> tuple[float, float, np.ndarray]:
        """Recalage rigide (rotation + translation) des deux nuages de points.

        L'écart de pointage est une translation de plusieurs milliers de
        pixels : un simple plus-proche-voisin ne peut pas l'absorber.

        On parcourt donc les rotations par pas de 6°, en votant à chaque fois
        pour la translation la plus fréquente avec des classes de 120 px. À
        cette densité d'étoiles (≈ 2200 par degré carré), une classe de
        120 × 120 px ne contient en moyenne que 0,06 étoile parasite : un pic
        de vote ne peut venir que du bon alignement. Les meilleurs candidats
        sont ensuite affinés par ICP (rotation rigide, moindres carrés).
        """
        candidates: list[tuple[int, float, np.ndarray]] = []
        for angle in np.arange(-180.0, 180.0, 6.0):
            rotated = self._rotate(detected, angle, center)
            count, offset = self._translation_vote(predicted, rotated)
            if offset is not None:
                candidates.append((count, float(angle), offset))

        candidates.sort(key=lambda item: -item[0])
        best_angle = 0.0
        best_offset = np.zeros(2)
        best_quality = float("inf")
        for _count, angle, offset in candidates[:3]:
            refined_angle, refined_offset, quality = self._icp(
                detected, predicted, center, angle, offset
            )
            if quality < best_quality:
                best_quality = quality
                best_angle = refined_angle
                best_offset = refined_offset
        return best_angle, best_quality, best_offset


class AstapSolver:
    """ASTAP : rapide, adapté au CM4 Lite 2 Go (cahier des charges §7.4)."""

    def __init__(
        self,
        optics: OpticsConfig,
        binary: str = "astap_cli",
        timeout_s: float = 45.0,
        search_radius_deg: float = 10.0,
    ) -> None:
        self.optics = optics
        self.binary = binary
        self.timeout_s = timeout_s
        self.search_radius_deg = search_radius_deg

    @property
    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def solve(self, frame: RawFrame) -> SolveResult:
        started = time.monotonic()
        if not self.available:
            return SolveResult(False, error=f"{self.binary} introuvable",
                               method="astap", duration_s=0.0)
        workdir = Path(tempfile.mkdtemp(prefix="solve-"))
        try:
            image = fits_work_copy(frame, workdir / "solve.fits")
            fov = self.optics.fov_width_deg
            command = [
                self.binary,
                "-f", str(image),
                "-fov", f"{fov:.3f}",
                "-r", f"{self.search_radius_deg:.0f}",
                "-s", "500",
                "-o", str(workdir / "solve.wcs"),
            ]
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=self.timeout_s,
                check=False,
            )
            wcs_path = workdir / "solve.wcs"
            if completed.returncode != 0 or not wcs_path.exists():
                return SolveResult(
                    False,
                    error=(completed.stderr or b"").decode("utf-8", "replace")[:200]
                    or "échec ASTAP",
                    method="astap",
                    duration_s=time.monotonic() - started,
                )
            return self._read_wcs(wcs_path, started)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _read_wcs(self, path: Path, started: float) -> SolveResult:
        from astropy.wcs import WCS

        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        # ASTAP écrit un FITS WCS complet : on le relit via astropy
        with __import__("warnings").catch_warnings():
            __import__("warnings").simplefilter("ignore")
            wcs = WCS(text) if text.lstrip().startswith(("SIMPLE", "WCSAXES")) else None
        if wcs is None:
            return SolveResult(False, error="WCS illisible", method="astap",
                               duration_s=time.monotonic() - started)
        ra = float(wcs.wcs.crval[0]) % 360.0
        dec = float(wcs.wcs.crval[1])
        scale = abs(float(wcs.wcs.cdelt[0])) * 3600.0
        rotation = math.degrees(math.atan2(wcs.wcs.cd[1][0], wcs.wcs.cd[1][1]))
        return SolveResult(
            True,
            ra=ra,
            dec=dec,
            rotation_deg=rotation % 360.0,
            scale_arcsec_px=scale,
            stars=0,
            duration_s=time.monotonic() - started,
            method="astap",
        )


class NullSolver:
    """Sans caméra : le pointage est accepté tel quel, sans recadrage."""

    def solve(self, _frame: RawFrame) -> SolveResult:
        return SolveResult(False, error="plate solving indisponible", method="none")
