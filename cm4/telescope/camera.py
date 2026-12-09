"""Caméra : acquisition RAW 10 bits et copies de travail.

Deux implémentations derrière la même interface :

- `Picamera2Camera` : matériel réel (IMX219). Le flux `raw` de Picamera2
  fournit les données Bayer 10 bits empaquetées ; elles sont enregistrées
  telles quelles, sans passer par l'ISP (cahier des charges §8.3).
- `SimulatedCamera` : rendu d'un champ d'étoiles de synthèse, utilisé par
  `--sim`. Il fournit aussi la liste des centroïdes d'étoiles détectées, ce
  qui remplace le détecteur réel dans la chaîne de plate solving.

Les fichiers RAW originaux ne sont jamais modifiés : seule une copie FITS
temporaire sert au solveur.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import CameraConfig, OpticsConfig
from .starfield import stars_in_box


@dataclass
class RawFrame:
    data: np.ndarray                 # uint16, valeurs 0..1023
    exposure_s: float
    timestamp: float
    commanded_ra: float = 0.0
    commanded_dec: float = 0.0
    true_ra: float = 0.0
    true_dec: float = 0.0
    rotation_deg: float = 0.0
    scale_arcsec_px: float = 0.0
    stars_px: np.ndarray | None = None
    camera: str = "sim"
    gain: float = 1.0
    temperature_c: float | None = None

    @property
    def width(self) -> int:
        return int(self.data.shape[1])

    @property
    def height(self) -> int:
        return int(self.data.shape[0])


# ----------------------------------------------------------------------
# Format RAW 10 bits
# ----------------------------------------------------------------------
def pack_raw10(data: np.ndarray) -> bytes:
    """Empaquette 4 pixels 10 bits dans 5 octets (ordre du capteur)."""
    return _raw10_buffer(data).tobytes()


def _raw10_buffer(data: np.ndarray) -> np.ndarray:
    """Octets empaquetés, sans la copie finale de `.tobytes()`.

    Les calculs restent en `uint16` : passer chaque pixel en `uint32` créait
    32 Mo de tableaux temporaires et allongeait le temps d'un facteur 2 sur
    le PC (`tools/bench_steps.py`), donc bien plus sur le CM4.
    """
    flat = np.asarray(data, dtype=np.uint16).ravel()
    if flat.size % 4:
        flat = np.concatenate([flat, np.zeros(4 - flat.size % 4, dtype=np.uint16)])
    values = flat.reshape(-1, 4)
    v0 = values[:, 0] & 0x3FF
    v1 = values[:, 1] & 0x3FF
    v2 = values[:, 2] & 0x3FF
    v3 = values[:, 3] & 0x3FF
    out = np.empty((values.shape[0], 5), dtype=np.uint8)
    out[:, 0] = v0 >> 2
    out[:, 1] = ((v0 & 0x03) << 6) | (v1 >> 4)
    out[:, 2] = ((v1 & 0x0F) << 4) | (v2 >> 6)
    out[:, 3] = ((v2 & 0x3F) << 2) | (v3 >> 8)
    out[:, 4] = v3 & 0xFF
    return out


def unpack_raw10(blob: bytes, width: int, height: int) -> np.ndarray:
    count = width * height
    raw = np.frombuffer(blob, dtype=np.uint8)
    groups = raw[: (count // 4) * 5].reshape(-1, 5).astype(np.uint16)
    values = np.empty((groups.shape[0], 4), dtype=np.uint16)
    values[:, 0] = (groups[:, 0].astype(np.uint16) << 2) | (groups[:, 1] >> 6)
    values[:, 1] = ((groups[:, 1] & 0x3F) << 4) | (groups[:, 2] >> 4)
    values[:, 2] = ((groups[:, 2] & 0x0F) << 6) | (groups[:, 3] >> 2)
    values[:, 3] = ((groups[:, 3] & 0x03) << 8) | groups[:, 4]
    flat = values.ravel()
    if flat.size >= count:
        return flat[:count].reshape(height, width).copy()
    padded = np.zeros(count, dtype=np.uint16)
    padded[: flat.size] = flat
    return padded.reshape(height, width)


def fits_work_copy(frame: RawFrame, path: str | Path) -> Path:
    """Écrit une copie FITS de travail (valeurs brutes, sans dématriçage)."""
    from astropy.io import fits

    header = fits.Header()
    header["CAMERA"] = (frame.camera, "sensor")
    # Commentaires en ASCII : astropy refuse les accents dans un en-tête FITS.
    header["EXPTIME"] = (frame.exposure_s, "exposure time (s)")
    header["GAIN"] = (frame.gain, "gain")
    header["BAYERPAT"] = ("RGGB", "IMX219 Bayer pattern")
    header["BITPIX10"] = (True, "10-bit values, not scaled")
    header["OBJRA"] = (frame.true_ra, "optical centre RA (deg)")
    header["OBJDEC"] = (frame.true_dec, "optical centre DEC (deg)")
    header["ROTATION"] = (frame.rotation_deg, "field rotation (deg)")
    header["SCALE"] = (frame.scale_arcsec_px, "plate scale (arcsec/px)")
    fits.PrimaryHDU(data=frame.data.astype(np.uint16), header=header).writeto(
        path, overwrite=True
    )
    return Path(path)


def sidecar_metadata(
    frame: RawFrame, target_id: str, site: dict | None, extra: dict | None = None
) -> dict:
    meta = {
        "format": "raw10",
        "width": frame.width,
        "height": frame.height,
        "bit_depth": 10,
        "bayer": "RGGB",
        "exposure_s": frame.exposure_s,
        "gain": frame.gain,
        "timestamp_unix": frame.timestamp,
        "timestamp_utc": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(frame.timestamp)
        ),
        "target": target_id,
        "commanded_center": {"ra": frame.commanded_ra, "dec": frame.commanded_dec},
        "optics": {
            "scale_arcsec_px": frame.scale_arcsec_px,
            "rotation_deg": frame.rotation_deg,
        },
        "camera": frame.camera,
        "temperature_c": frame.temperature_c,
        "site": site,
    }
    if extra:
        meta.update(extra)
    return meta


def write_raw_frame(
    frame: RawFrame,
    directory: str | Path,
    target_id: str,
    sequence: int,
    site: dict | None = None,
    label: str | None = None,
    extra: dict | None = None,
) -> tuple[Path, Path]:
    """Écrit l'original `.raw10` et sa métadonnée `.json` (jamais modifiés).

    `label` remplace le préfixe `target_id` dans le nom de fichier : une
    session en mosaïque écrit ainsi `<cible>_p2_...` sans ambiguïté.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(frame.timestamp))
    base = f"{label or target_id or 'SKY'}_{stamp}_{sequence:06d}"
    raw_path = directory / f"{base}.raw10"
    # memoryview : écrit le tableau empaqueté sans copier 10 Mo de plus.
    raw_path.write_bytes(memoryview(_raw10_buffer(frame.data)))
    meta_path = directory / f"{base}.json"
    meta_path.write_text(
        json.dumps(
            sidecar_metadata(frame, target_id, site, extra),
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return raw_path, meta_path


# ----------------------------------------------------------------------
# Caméra simulée
# ----------------------------------------------------------------------
PSF_SIGMA_PX = 1.6
BACKGROUND_ADU = 180.0
READ_NOISE_ADU = 6.0


@dataclass
class SimulatedCamera:
    optics: OpticsConfig = field(default_factory=OpticsConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    seed: int = 12345

    @property
    def plate_scale(self) -> float:
        return self.optics.plate_scale_arcsec_px

    @staticmethod
    def limiting_magnitude(exposure_s: float, gain: float) -> float:
        """Mag limite approximative : plus la pose est longue, plus on descend.

        Utilisée aussi par le solveur simulé pour ne comparer que les étoiles
        réellement détectables dans l'image.
        """
        return 12.5 + 1.5 * np.log10(max(0.5, exposure_s)) + np.log10(max(1.0, gain))

    def _project(
        self, ra: np.ndarray, dec: np.ndarray, ra0: float, dec0: float, rotation_deg: float
    ) -> tuple[np.ndarray, np.ndarray]:
        """Projection gnomonique simple autour de (ra0, dec0), en pixels.

        x croît vers l'est, y croît vers le nord (l'image est ensuite écrite
        ligne 0 en haut, comme un capteur lu de haut en bas).
        """
        xi = (ra - ra0) * np.cos(np.radians(dec0)) * 3600.0 / self.plate_scale
        eta = (dec - dec0) * 3600.0 / self.plate_scale
        rot = np.radians(rotation_deg)
        xr = xi * np.cos(rot) + eta * np.sin(rot)
        yr = -xi * np.sin(rot) + eta * np.cos(rot)
        width = self.optics.sensor_width_px
        height = self.optics.sensor_height_px
        return xr + width / 2.0, height / 2.0 - yr

    def capture(
        self,
        exposure_s: float,
        commanded_ra: float,
        commanded_dec: float,
        true_ra: float,
        true_dec: float,
        rotation_deg: float = 0.0,
        noise: bool = True,
    ) -> RawFrame:
        width = self.optics.sensor_width_px
        height = self.optics.sensor_height_px
        fov_w = width * self.plate_scale / 3600.0
        fov_h = height * self.plate_scale / 3600.0

        ra, dec, mag = stars_in_box(true_ra, true_dec, fov_w * 1.3, fov_h * 1.3)
        x, y = self._project(ra, dec, true_ra, true_dec, rotation_deg)

        inside = (x >= 0) & (x < width) & (y >= 0) & (y < height)
        x, y, mag = x[inside], y[inside], mag[inside]

        # pose courte : les plus faibles ne sortent pas du bruit
        limiting_mag = self.limiting_magnitude(exposure_s, self.camera.gain)
        visible = mag <= limiting_mag
        x, y, mag = x[visible], y[visible], mag[visible]

        image = np.full((height, width), BACKGROUND_ADU, dtype=np.float32)
        if noise:
            rng = np.random.default_rng(self.seed + int(time.time() * 10) % 100000)
            image += rng.normal(0.0, READ_NOISE_ADU, size=image.shape)

        # empilement de petites PSF gaussiennes autour de chaque étoile
        sigma = PSF_SIGMA_PX
        radius = int(4 * sigma)
        for sx, sy, m in zip(x, y, mag):
            flux = 10 ** (-0.4 * (m - 8.0)) * max(1.0, exposure_s) * 400.0
            ix, iy = int(round(sx)), int(round(sy))
            x0, x1 = max(0, ix - radius), min(width, ix + radius + 1)
            y0, y1 = max(0, iy - radius), min(height, iy + radius + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1]
            stamp = np.exp(
                -(((xx - sx) ** 2 + (yy - sy) ** 2) / (2.0 * sigma**2))
            )
            image[y0:y1, x0:x1] += (flux * stamp).astype(np.float32)

        data = np.clip(image, 0, 1023).astype(np.uint16)

        detected = np.column_stack(
            [
                x[np.argsort(mag)],
                y[np.argsort(mag)],
                np.sort(mag),
            ]
        )
        # centroïdes bruités : ~0,2 px, comme un vrai détecteur
        if detected.size:
            rng = np.random.default_rng(self.seed + 7)
            detected[:, :2] += rng.normal(0.0, 0.2, size=(detected.shape[0], 2))

        return RawFrame(
            data=data,
            exposure_s=exposure_s,
            timestamp=time.time(),
            commanded_ra=commanded_ra,
            commanded_dec=commanded_dec,
            true_ra=true_ra,
            true_dec=true_dec,
            rotation_deg=rotation_deg,
            scale_arcsec_px=self.plate_scale,
            stars_px=detected,
            camera="sim",
            gain=self.camera.gain,
            temperature_c=18.5,
        )


# ----------------------------------------------------------------------
# Caméra réelle
# ----------------------------------------------------------------------
class Picamera2Camera:
    """IMX219 via Picamera2, flux raw (Bayer 10 bits empaqueté)."""

    def __init__(self, optics: OpticsConfig, camera: CameraConfig) -> None:
        from picamera2 import Picamera2  # import paresseux : absent en dev

        self.optics = optics
        self.camera = camera
        self._picam = Picamera2()
        config = self._picam.create_still_configuration(
            raw={"size": (optics.sensor_width_px, optics.sensor_height_px)},
            buffer_count=2,
        )
        self._picam.configure(config)
        self._picam.start()

    def capture(
        self,
        exposure_s: float,
        commanded_ra: float,
        commanded_dec: float,
        true_ra: float,
        true_dec: float,
        rotation_deg: float = 0.0,
    ) -> RawFrame:
        import numpy as np

        self._picam.set_controls({"ExposureTime": int(exposure_s * 1e6)})
        request = self._picam.capture_request()
        try:
            raw = request.make_array("raw")
            metadata = request.get_metadata()
        finally:
            request.release()
        data = np.asarray(raw, dtype=np.uint16) & 0x3FF
        return RawFrame(
            data=data,
            exposure_s=exposure_s,
            timestamp=time.time(),
            commanded_ra=commanded_ra,
            commanded_dec=commanded_dec,
            true_ra=true_ra,
            true_dec=true_dec,
            rotation_deg=rotation_deg,
            scale_arcsec_px=self.optics.plate_scale_arcsec_px,
            stars_px=None,
            camera="imx219",
            gain=self.camera.gain,
            temperature_c=metadata.get("SensorTemperature"),
        )

    def close(self) -> None:
        self._picam.stop()
        self._picam.close()


class NullCamera:
    """Aucune caméra disponible : le pointage se fait sans recadrage."""

    def capture(self, *_args, **_kwargs) -> RawFrame:  # pragma: no cover - chemin matériel
        raise RuntimeError("aucune caméra disponible")
