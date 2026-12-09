"""Orchestration du télescope (CM4).

Le service est le seul propriétaire de l'état : il sérialise les séquences
longues (référencement, pointage, alignement), interroge la monture par le
protocole TSP1, mesure le champ par plate solving et expose un état complet
à l'interface web.

Toutes les erreurs destinées à l'utilisateur passent par `ServiceError`
(code stable + message français), ce qui permet à l'ESP32 et au navigateur
d'afficher un message utile sans interpréter de texte technique.
"""

from __future__ import annotations

import math
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.time import Time

from . import VERSION
from . import astronomy, protocol as p, safety
from .astronomy import Observer
from .camera import (
    NullCamera,
    Picamera2Camera,
    RawFrame,
    SimulatedCamera,
    write_raw_frame,
)
from .catalog import Catalog, CatalogEntry
from .config import Config
from .link import LinkError, LoopbackEnd, MotorError, MotorLink, SerialTransport
from .motor_sim import SimulatedMotorController
from .mount import Measurement, MountGeometry, PointingModel
from .platesolve import AstapSolver, NullSolver, SimulatedSolver, SolveResult

SIDEREAL_ARCsec_S = 15.041067
SOLVE_MIN_GAP_S = 15.0  # écart mini entre deux mesures de pointage
SOLVE_FAILURE_LIMIT = 2  # échecs de plate solving avant de repointer

# Décalage de mise en station « réel » de la simulation : ~0,25° d'erreur
# polaire et ~0,08° de cone, ce que le plate solving doit corriger.
SIM_TRUTH_PARAMS = np.array([0.18, 0.12, -0.09, -0.13, 0.10, 0.04], dtype=float)
SIM_CAMERA_ROTATION_DEG = 12.0


@dataclass
class SessionState:
    active: bool = False
    paused: bool = False
    pause_reason: str | None = None
    target_id: str | None = None
    frames: int = 0
    exposure_s: float = 10.0
    started_at: str | None = None
    last_frame: dict | None = None
    directory: Path | None = None
    # Mosaïque : zone définie par deux coins opposés, puis grille calculée.
    zone: list[list[float]] | None = None
    patch_cols: int = 1
    patch_rows: int = 1
    patch_total: int = 1
    patch_index: int = 0
    patch_frames: int = 0
    frames_per_patch: int = 0
    deadline_unix: float | None = None
    deadline_reason: str | None = None
    end_reason: str | None = None


@dataclass
class AlignState:
    active: bool = False
    step: int = 0
    stars_total: int = 0
    star: dict | None = None
    measurements: list[Measurement] = field(default_factory=list)
    used_ids: list[str] = field(default_factory=list)
    rms_arcsec: float | None = None


class ServiceError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)


class TelescopeService:
    def __init__(
        self,
        config: Config,
        sim: bool = True,
        storage_root: str | Path | None = None,
        clock=None,
    ) -> None:
        self.config = config
        self.sim = sim
        self.catalog = Catalog(config.catalog_path or None)
        self.geometry = MountGeometry(config.mount)
        self.observer = Observer(
            config.site.lat, config.site.lon, config.site.height_m
        )
        self.site_source = config.site.source
        self.site_valid = bool(config.site.valid)
        self.tz_offset_min = config.site.tz_offset_min

        self.model = PointingModel()
        self.truth = PointingModel(SIM_TRUTH_PARAMS.copy(), 3, 0.0) if sim else None

        self._clock = clock or astronomy.utc_now
        self._lock = threading.RLock()
        self._started_at = time.monotonic()

        self.state_name = "BOOT"
        self.message = "Démarrage"
        self.errors: list[dict] = []

        self.selected: CatalogEntry | None = None
        self.pointing: dict | None = None
        self.last_solve: SolveResult | None = None
        self._last_solve_mono = 0.0
        self._solve_failures = 0
        self.session = SessionState(
            exposure_s=config.camera.exposure_s,
            directory=self._storage_root(storage_root),
        )
        self.align = AlignState()

        self._op_thread: threading.Thread | None = None
        self._op_stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._monitor_stop = threading.Event()
        self._session_thread: threading.Thread | None = None
        self._session_stop = threading.Event()

        # --- matériel / simulation ------------------------------------
        self.motor_device: SimulatedMotorController | None = None
        if sim:
            self.motor_device = SimulatedMotorController(config.mount).start()
            transport = self.motor_device.cm4_transport
        else:
            transport = SerialTransport(
                config.links.motor_port, config.links.motor_baud
            )
        self.motor = MotorLink(
            transport,
            ack_timeout_s=config.links.ack_timeout_s,
            retries=config.links.retries,
            heartbeat_s=config.links.heartbeat_s,
            link_loss_s=config.links.link_loss_s,
        )
        self.motor.start()

        if sim:
            self.camera = SimulatedCamera(config.optics, config.camera)
            self.solver = SimulatedSolver(config.optics)
            self.camera_name = "sim"
        else:
            try:
                self.camera = Picamera2Camera(config.optics, config.camera)
                self.camera_name = "imx219"
            except Exception as exc:  # noqa: BLE001 - matériel absent
                self.camera = NullCamera()
                self.camera_name = "absent"
                self.errors.append(
                    {"code": "NO_CAMERA", "message": f"Caméra indisponible : {exc}"}
                )
            astap = AstapSolver(config.optics)
            self.solver = astap if astap.available else NullSolver()

        self._tracking = False
        self._dec_rate_msteps = 0
        # Centre visé pour les corrections caméra : le centre du patch en
        # mosaïque, la cible entière sinon (None = `selected`).
        self.aim: tuple[float, float] | None = None
        self._patches: list[dict] = []
        self._target_cache: dict[tuple[str, int], dict] = {}
        self._horizon_cache: dict[tuple[str, int], float | None] = {}
        self._pointing_stamp: Time | None = None
        self._set_state("IDLE", "Prêt — référencement requis")

    # ==================================================================
    # utilitaires
    # ==================================================================
    def _storage_root(self, override: str | Path | None) -> Path:
        root = Path(override) if override else Path(self.config.storage.root)
        return root if root.is_absolute() else (Path.cwd() / root).resolve()

    def now(self) -> Time:
        return self._clock()

    def _set_state(self, name: str, message: str | None = None) -> None:
        with self._lock:
            self.state_name = name
            if message is not None:
                self.message = message

    def _add_error(self, code: str, message: str) -> None:
        with self._lock:
            if not any(e["code"] == code for e in self.errors):
                self.errors.append({"code": code, "message": message})

    def _clear_error(self, code: str) -> None:
        with self._lock:
            self.errors = [e for e in self.errors if e["code"] != code]

    @property
    def homed(self) -> bool:
        status = self.motor.status
        return bool(status and status.ad_homed and status.dec_homed)

    @property
    def busy(self) -> bool:
        return bool(self._op_thread and self._op_thread.is_alive())

    def _motor_link_ok(self) -> bool:
        return self.motor.linked

    # ==================================================================
    # état public
    # ==================================================================
    def state(self) -> dict:
        now = self.now()
        status = self.motor.status
        mech = self._mech_now(status)
        lst = astronomy.sidereal_time_deg(now, self.observer)

        pointing = None
        if self.pointing:
            pointing = dict(self.pointing)
            # L'âge est recalculé à chaque état : c'est ce qui permet à
            # l'interface d'afficher « mesure caméra · 4 s » (docs/api.md).
            stamp = self._pointing_stamp
            age = 0.0 if stamp is None else max(0.0, (now - stamp).sec)
            pointing["age_s"] = round(age, 1)
        elif mech is not None:
            ha, dec = self.model.mech_to_true(*mech)
            pointing = self._pointing_payload(
                (lst - ha) % 360.0, dec, now, source="model"
            )

        target = None
        if self.selected is not None:
            target = self._target_payload(self.selected, now)

        sun_alt, sun_az = astronomy.sun_altaz_cached(now, self.observer)

        mount = {
            "ad": self._axis_payload(
                status.pos_ad if status else 0,
                self.geometry.ad_steps_to_deg(status.pos_ad) if status else 0.0,
                status.rate_ad if status else 0,
                bool(status and status.ad_flags & p.AXF_HOMED),
                bool(status and status.ad_flags & p.AXF_MOVING),
                bool(status and status.ad_flags & p.AXF_LIMIT_MIN),
                bool(status and status.ad_flags & p.AXF_DRIVER_FAULT),
            ),
            "dec": self._axis_payload(
                status.pos_dec if status else 0,
                self.geometry.dec_steps_to_deg(status.pos_dec) if status else 0.0,
                status.rate_dec if status else 0,
                bool(status and status.dec_flags & p.AXF_HOMED),
                bool(status and status.dec_flags & p.AXF_MOVING),
                bool(status and status.dec_flags & p.AXF_LIMIT_MIN),
                bool(status and status.dec_flags & p.AXF_DRIVER_FAULT),
            ),
            "tracking": self._tracking,
            "tracking_rate_arcsec_s": SIDEREAL_ARCsec_S,
            "busy": self.busy,
            "state": p.STATE_NAMES.get(status.state, "unknown") if status else "unknown",
        }

        free_gb = 0.0
        storage_ok = False
        try:
            root = self.session.directory or Path(".")
            root.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(root)
            free_gb = round(usage.free / 1e9, 1)
            storage_ok = usage.free > self.config.storage.free_space_min_mb * 1e6
        except OSError:
            storage_ok = False

        return {
            "system": {
                "state": self.state_name,
                "message": self.message,
                "errors": list(self.errors),
                "utc": astronomy.iso_utc(now),
                "local": astronomy.local_iso(now, self.tz_offset_min),
                "site": {
                    "lat": self.observer.lat_deg,
                    "lon": self.observer.lon_deg,
                    "height_m": self.observer.height_m,
                    "source": self.site_source,
                    "valid": self.site_valid,
                },
                "homed": self.homed,
                "aligned": self.model.is_aligned,
                "alignment": {
                    "stars": self.model.n_stars,
                    "rms_arcsec": (
                        None
                        if math.isinf(self.model.rms_arcsec)
                        else round(self.model.rms_arcsec, 1)
                    ),
                },
                "link": {
                    "motor": "ok" if self.motor.linked else "lost",
                    "last_rx_ms": self.motor.last_rx_ms,
                },
                "sun": {
                    "alt": round(sun_alt, 2),
                    "az": round(sun_az, 2),
                    "exclusion_deg": self.config.safety.sun_exclusion_deg,
                },
                "version": {
                    "cm4": VERSION,
                    "motor_fw": "1.0.0" if self.motor.linked else "—",
                    "protocol": 1,
                },
                "storage": {
                    "path": str(self.session.directory or ""),
                    "ok": storage_ok,
                    "free_gb": free_gb,
                },
            },
            "target": target,
            "pointing": pointing,
            "mount": mount,
            "camera": {
                "present": self.camera_name != "absent",
                "mode": "raw10",
                "width": self.config.optics.sensor_width_px,
                "height": self.config.optics.sensor_height_px,
                "exposure_s": self.session.exposure_s,
                "scale_arcsec_px": round(self.config.optics.plate_scale_arcsec_px, 3),
            },
            "platesolve": {
                "solver": (
                    "sim"
                    if self.sim
                    else ("astap" if isinstance(self.solver, AstapSolver) else "none")
                ),
                "last": self._solve_payload(),
            },
            "mosaic": {
                "overlap": self.config.mosaic.overlap,
                "max_patches": self.config.mosaic.max_patches,
                "fov_width_deg": round(self.config.optics.fov_width_deg, 6),
                "fov_height_deg": round(self.config.optics.fov_height_deg, 6),
            },
            "session": {
                "active": self.session.active,
                "paused": self.session.paused,
                "pause_reason": self.session.pause_reason,
                "target_id": self.session.target_id,
                "frames": self.session.frames,
                "exposure_s": self.session.exposure_s,
                "started_at": self.session.started_at,
                "last_frame": self.session.last_frame,
                "zone": self.session.zone,
                "patch_cols": self.session.patch_cols,
                "patch_rows": self.session.patch_rows,
                "patch_total": self.session.patch_total,
                "patch_index": self.session.patch_index,
                "patch_frames": self.session.patch_frames,
                "frames_per_patch": self.session.frames_per_patch,
                "minutes_left": self._minutes_left(now),
                "deadline_reason": self.session.deadline_reason,
                "end_reason": self.session.end_reason,
            },
            "align": {
                "active": self.align.active,
                "step": self.align.step,
                "stars_total": self.align.stars_total,
                "star": self.align.star,
            },
        }

    def _pointing_payload(
        self,
        ra: float,
        dec: float,
        now: Time,
        error_arcsec: float | None = None,
        source: str = "solve",
        age_s: float = 0.0,
    ) -> dict:
        """Payload `pointing` unique (état, GoTo, suivi).

        L'altitude vient de la forme fermée avec l'angle horaire de rotation
        terrestre : ~1" d'écart avec astropy pour ~1 µs, alors que la
        transformée complète coûtait 3,5 ms à chaque rafraîchissement. Une
        seule implémentation évite que les trois appelants divergent.
        """
        ha_era = astronomy.wrap180(astronomy.local_era_deg(now, self.observer) - ra)
        alt, az = astronomy.altaz_from_ha(ha_era, dec, self.observer.lat_deg)
        self._pointing_stamp = now
        return {
            "ra": round(ra, 4),
            "dec": round(dec, 4),
            "alt": round(alt, 2),
            "az": round(az, 2),
            "error_arcsec": None if error_arcsec is None else round(error_arcsec, 1),
            "source": source,
            "age_s": round(age_s, 1),
        }

    def _axis_payload(
        self,
        steps: int,
        deg: float,
        rate: int,
        homed: bool,
        moving: bool,
        limit: bool,
        fault: bool,
    ) -> dict:
        return {
            "position_deg": round(astronomy.wrap180(deg), 3),
            "steps": int(steps),
            "rate_msteps_s": int(rate),
            "homed": homed,
            "moving": moving,
            "limit": limit,
            "fault": fault,
        }

    def _solve_payload(self) -> dict | None:
        result = self.last_solve
        if result is None:
            return None
        return {
            "ok": result.ok,
            "ra": round(result.ra, 4),
            "dec": round(result.dec, 4),
            "rotation_deg": round(result.rotation_deg, 2),
            "scale_arcsec_px": round(result.scale_arcsec_px, 3),
            "stars": result.stars,
            "duration_s": round(result.duration_s, 2),
            "method": result.method,
            "error": result.error,
            "at": getattr(result, "at", None) or "",
        }

    def _mech_now(self, status=None) -> tuple[float, float] | None:
        status = status or self.motor.status
        if status is None:
            return None
        return self.geometry.steps_to_mech(status.pos_ad, status.pos_dec)

    # ==================================================================
    # cible
    # ==================================================================
    def _target_payload(self, entry: CatalogEntry, now: Time | None = None) -> dict:
        now = now or self.now()
        key = (entry.id, int(now.unix // 30))
        cached = self._target_cache.get(key)
        if cached is not None:
            return cached

        coord = self.catalog.coord(entry, now, self.observer)
        ra_app, dec_app = astronomy.apparent_radec(coord, now)
        # Altitude/azimut : transformée astropy complète, comme la sécurité —
        # c'est elle qui décide de la disponibilité affichée. Le résultat est
        # mutualisé 30 s, son coût (~5 ms) est donc négligeable.
        alt, az = astronomy.to_altaz(coord, now, self.observer)

        reason = None
        visible = alt >= self.config.safety.min_altitude_deg
        if not visible:
            reason = "Sous l'horizon"

        verdict = safety.check_target(
            coord, now, self.observer, self.config.safety
        )
        goto_allowed = verdict.allowed and self.site_valid
        if not self.site_valid:
            reason = reason or "Position du site inconnue"
        elif not verdict.allowed:
            reason = reason or verdict.message

        minutes = None
        if visible:
            lst = astronomy.sidereal_time_deg(now, self.observer)
            minutes = self._minutes_to_horizon(
                entry.id,
                astronomy.wrap180(lst - ra_app),
                dec_app,
                now,
            )

        payload = {
            "id": entry.id,
            "name": entry.name,
            "type": entry.type,
            "type_label": entry.type_label,
            "category": entry.category,
            "magnitude": entry.magnitude,
            "ra": round(ra_app, 4),
            "dec": round(dec_app, 4),
            "alt": round(alt, 2),
            "az": round(az, 2),
            "visible": visible,
            "reason": reason,
            "minutes_to_horizon": None if minutes is None else round(minutes, 1),
            "goto_allowed": bool(goto_allowed),
            "width_arcmin": entry.width_arcmin,
            "height_arcmin": entry.height_arcmin,
            "plan": self._plan_preview(entry, coord, now),
        }
        if len(self._target_cache) > 64:
            self._target_cache.clear()
        self._target_cache[key] = payload
        return payload

    def _target_zone(
        self, entry: CatalogEntry, now: Time, coord=None
    ) -> list[tuple[float, float]]:
        """Rectangle qui englobe l'objet, centré sur lui.

        La taille vient du catalogue (arcmin) ; une étoile de taille nulle
        donne un seul champ. La largeur est divisée par cos(DEC) pour que le
        rectangle garde sa taille réelle sur le ciel.
        """
        coord = coord or self.catalog.coord(entry, now, self.observer)
        icrs = coord.icrs
        ra = float(icrs.ra.deg)
        dec = float(icrs.dec.deg)
        half_w = min(30.0, max(0.0, (entry.width_arcmin or 0.0) / 120.0))
        half_h = min(30.0, max(0.0, (entry.height_arcmin or 0.0) / 120.0))
        cos_dec = max(0.2, math.cos(math.radians(dec)))
        d_ra = half_w / cos_dec
        return [
            ((ra - d_ra) % 360.0, max(-89.0, dec - half_h)),
            ((ra + d_ra) % 360.0, min(89.0, dec + half_h)),
        ]

    def _plan_preview(self, entry: CatalogEntry, coord, now: Time) -> dict | None:
        """Champs et temps par champ, calculés avant le démarrage."""
        try:
            corners = self._target_zone(entry, now, coord)
            patches, cols, rows = self._zone_patches(corners)
        except ServiceError:
            return None
        budget_s, _ = self._session_budget(corners, now)
        exposure = max(0.1, float(self.config.camera.exposure_s))
        frame_s = exposure + self._frame_processing_s()
        frames = self._frames_per_patch(budget_s, len(patches), exposure)
        volume = frames * len(patches) * self._frame_bytes()
        free_bytes, reserve = self._free_space()
        return {
            "cols": cols,
            "rows": rows,
            "patches": len(patches),
            "frames_per_patch": frames,
            "seconds_per_patch": round(frames * frame_s, 1),
            "seconds_per_frame": round(frame_s, 1),
            "bytes": volume,
            "free_bytes": free_bytes,
            "storage_ok": free_bytes - reserve >= volume,
        }

    def _frame_bytes(self) -> int:
        """Taille d'une image brute : 10 bits par pixel, sans compression."""
        return (
            self.config.optics.sensor_width_px
            * self.config.optics.sensor_height_px
            * 10
            // 8
        )

    def _free_space(self) -> tuple[int, int]:
        """Espace libre du disque et réserve gardée par la sécurité."""
        reserve = self.config.storage.free_space_min_mb * 1_000_000
        try:
            root = Path(self.config.storage.root)
            root.mkdir(parents=True, exist_ok=True)
            return shutil.disk_usage(root).free, reserve
        except OSError:
            return 0, reserve

    def _frames_per_patch(
        self, budget_s: float, count: int, exposure: float
    ) -> int:
        """Poses par champ : le temps disponible, partagé à parts égales.

        Chaque passage sur la grille repointe tous les champs : le coût de
        pointage est donc compté une fois par passage. Une pose coûte aussi
        le processeur d'une image (empaquetage, écriture, mesure) : sur le
        CM4, ce temps s'ajoute à la pose.
        """
        passes = max(1, self.config.mosaic.passes)
        frame_s = exposure + self._frame_processing_s()
        room_s = budget_s / count - passes * self.config.mosaic.overhead_s
        return max(1, int(max(0.0, room_s) // frame_s))

    def _frame_processing_s(self) -> float:
        """Temps processeur par image, hors pose : mesure de la campagne.

        Sur le CM4 : empaquetage RAW 10 bits, écriture de l'image et de la
        métadonnée, mesure de pointage une image sur deux. Valeur mesurée
        (`cm4/tools/bench_steps.py`, facteur 8) : environ 1,1 s.
        """
        return max(0.0, float(self.config.mosaic.frame_processing_s))

    def _passes(self, frames: int) -> list[int]:
        """Nombre de poses de chaque passage sur la grille.

        Les poses d'un champ sont réparties en plusieurs passages alternés
        plutôt qu'en un seul bloc : si la météo change en cours de session,
        chaque champ reçoit la même part de bon et de mauvais ciel.
        """
        frames = max(1, frames)
        passes = max(1, min(self.config.mosaic.passes, frames))
        base, extra = divmod(frames, passes)
        return [base + (1 if index < extra else 0) for index in range(passes)]

    def _minutes_to_horizon(
        self, object_id: str, ha_deg: float, dec_deg: float, now: Time
    ) -> float | None:
        """Minutes avant le coucher, mutualisées 5 min.

        Forme fermée (cf. `astronomy.next_horizon_crossing_minutes`) : ~5 µs
        au lieu des 37 ms d'une série de 289 altitudes, et la valeur est de
        toute façon arrondie à la minute à l'affichage.
        """
        key = (object_id, int(now.unix // 300))
        if key in self._horizon_cache:
            return self._horizon_cache[key]
        if len(self._horizon_cache) > 64:
            self._horizon_cache.clear()
        value = astronomy.next_horizon_crossing_minutes(
            ha_deg,
            dec_deg,
            self.observer.lat_deg,
            max(0.0, self.config.safety.min_altitude_deg),
        )
        self._horizon_cache[key] = value
        return value

    def select_target(self, object_id: str) -> dict:
        entry = self.catalog.get(object_id)
        if entry is None:
            raise ServiceError("NOT_FOUND", f"Objet inconnu : {object_id}", 404)
        with self._lock:
            self.selected = entry
        return self._target_payload(entry)

    # ==================================================================
    # site
    # ==================================================================
    def set_site(self, payload: dict) -> dict:
        try:
            lat = float(payload["lat"])
            lon = float(payload["lon"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ServiceError("BAD_REQUEST", "Latitude et longitude requises.") from exc
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
            raise ServiceError("BAD_REQUEST", "Coordonnées géographiques invalides.")
        height = float(payload.get("height_m") or 0.0)
        if not (-500.0 <= height <= 9000.0):
            height = 0.0
        tz_offset = payload.get("tz_offset_min")
        try:
            tz_offset = int(tz_offset) if tz_offset is not None else self.tz_offset_min
        except (TypeError, ValueError):
            tz_offset = self.tz_offset_min

        # Cohérence de l'heure fournie par le téléphone (cahier des charges §6.1)
        utc_value = payload.get("utc") or payload.get("time")
        if utc_value:
            try:
                phone_time = astronomy.parse_time(utc_value)
            except Exception as exc:  # noqa: BLE001 - format libre
                raise ServiceError("BAD_REQUEST", "Date/heure illisible.") from exc
            delta = abs((phone_time - self.now()).sec)
            if delta > self.config.safety.site_time_tolerance_s:
                raise ServiceError(
                    "BAD_REQUEST",
                    f"Heure du téléphone incohérente avec le CM4 ({delta:.0f} s "
                    "d'écart) : vérifier la montre de l'appareil.",
                )

        with self._lock:
            self.observer = Observer(lat, lon, height)
            self.site_source = payload.get("source") or "phone"
            self.site_valid = True
            # Altitude/visibilité/coucher dépendent du lieu : les caches de
            # cible (30 s) et de coucher (5 min) seraient sinon périmés.
            self._target_cache.clear()
            self._horizon_cache.clear()
            self.tz_offset_min = tz_offset
            self.config.site = type(self.config.site)(
                lat=lat,
                lon=lon,
                height_m=height,
                tz_offset_min=tz_offset,
                source=self.site_source,
                valid=True,
            )
            self._target_cache.clear()
        return self.state()["system"]

    # ==================================================================
    # référencement
    # ==================================================================
    def home(self) -> None:
        if self.busy:
            raise ServiceError("BUSY", "Une séquence est déjà en cours.", 409)
        self._op_stop.clear()
        self._op_thread = threading.Thread(
            target=self._home_task, name="op-home", daemon=True
        )
        self._op_thread.start()

    def _home_task(self) -> None:
        self._set_state("HOMING", "Référencement des deux axes")
        self._stop_tracking()
        try:
            self._check_link()
            result = self.motor.home(p.AXIS_BOTH, timeout=240.0)
            mask, _pa, _pd, code = p.decode_home_done(result.payload)
            if code != 0:
                raise ServiceError(
                    "LIMIT",
                    "Capteur Home non atteint : vérifier le capteur et le débattement.",
                )
            self.motor.set_limits(
                self.geometry.ad_limits().min_steps,
                self.geometry.ad_limits().max_steps,
                self.geometry.dec_limits().min_steps,
                self.geometry.dec_limits().max_steps,
            )
            self.motor.get_status()
            with self._lock:
                # Le référencement ne renseigne pas l'orientation réelle du
                # ciel : l'alignement doit être refait (§10.4).
                self.model = PointingModel()
                self.pointing = None
                self._dec_rate_msteps = 0
                self._set_state("IDLE", "Référencé — alignement à effectuer")
            self._clear_error("LINK")
        except (ServiceError, LinkError, MotorError) as exc:
            self._fail("HOMING", str(exc))

    # ==================================================================
    # pointage
    # ==================================================================
    def goto(self, object_id: str) -> dict:
        entry = self.catalog.get(object_id)
        if entry is None:
            raise ServiceError("NOT_FOUND", f"Objet inconnu : {object_id}", 404)
        if self.busy:
            raise ServiceError("BUSY", "Une séquence est déjà en cours.", 409)
        if self.session.active:
            raise ServiceError(
                "BUSY", "Arrêtez l'acquisition avant un nouveau pointage.", 409
            )
        if not self.site_valid:
            raise ServiceError(
                "NO_SITE", "Position géographique inconnue : envoyer la position du téléphone."
            )
        if not self._motor_link_ok():
            raise ServiceError("LINK", "Liaison moteur perdue.", 503)
        if not self.homed:
            raise ServiceError("NOT_HOMED", "Axes non référencés : lancer le référencement.")

        self._plan_goto(entry)  # valide avant de lancer la séquence

        with self._lock:
            self.selected = entry
            self.aim = None
        self._op_stop.clear()
        self._op_thread = threading.Thread(
            target=self._goto_task, args=(entry,), name="op-goto", daemon=True
        )
        self._op_thread.start()
        return {"ok": True, "accepted": True, "state": self.state_name}

    def _plan_goto(self, entry: CatalogEntry, now: Time | None = None):
        now = now or self.now()
        coord = self.catalog.coord(entry, now, self.observer)
        verdict = safety.check_target(coord, now, self.observer, self.config.safety)
        if not verdict.allowed:
            raise ServiceError(verdict.code or "UNAVAILABLE_TARGET", verdict.message, 422)

        ra_app, dec_app = astronomy.apparent_radec(coord, now)
        ha_true = astronomy.wrap180(
            astronomy.sidereal_time_deg(now, self.observer) - ra_app
        )
        ha_mech, dec_mech = self.model.true_to_mech(ha_true, dec_app)
        limits = safety.check_axis_limits(self.geometry, ha_mech, dec_mech)
        if not limits.allowed:
            raise ServiceError(limits.code or "LIMIT", limits.message, 422)

        current = self._mech_now()
        if current is not None:
            duration = self.geometry.slew_duration_s(
                self.geometry.mech_to_steps(*current),
                self.geometry.mech_to_steps(ha_mech, dec_mech),
            )
            path = safety.check_slew_path(
                self.geometry,
                self.model,
                self.observer,
                now,
                self.config.safety,
                current,
                (ha_mech, dec_mech),
                slew_duration_s=duration,
            )
            if not path.allowed:
                raise ServiceError(path.code or "LIMIT", path.message, 422)
        return coord, ha_true, dec_app, ha_mech, dec_mech

    def _goto_task(
        self, entry: CatalogEntry, aim: tuple[float, float] | None = None
    ) -> None:
        """Pointe `entry`, ou le point fixe `aim` (centre d'un patch)."""
        self.aim = aim
        self._set_state("GOTO", f"Pointage vers {entry.name}")
        try:
            self._check_link()
            target_ha = None
            target_dec = None
            mech_target = None
            # Correction cumulée issue des mesures caméra : elle doit survivre
            # d'un essai au suivant, sinon chaque itération repart vers la même
            # position modèle et n'apporte aucun gain.
            corr_ha = 0.0
            corr_dec = 0.0
            tolerance = self.config.mount.goto_tolerance_arcsec
            max_iterations = max(1, self.config.mount.goto_max_iterations)

            for attempt in range(1, max_iterations + 1):
                now = self.now()
                coord = (
                    astronomy.equatorial(*aim)
                    if aim is not None
                    else self.catalog.coord(entry, now, self.observer)
                )
                ra_app, dec_app = astronomy.apparent_radec(coord, now)
                target_ha = astronomy.wrap180(
                    astronomy.sidereal_time_deg(now, self.observer) - ra_app
                )
                target_dec = dec_app
                mech_model = self.model.true_to_mech(target_ha, target_dec)
                mech_target = (
                    astronomy.wrap180(mech_model[0] + corr_ha),
                    mech_model[1] + corr_dec,
                )
                verdict = safety.check_axis_limits(self.geometry, *mech_target)
                if not verdict.allowed:
                    raise ServiceError(verdict.code or "LIMIT", verdict.message, 422)

                self._execute_move(mech_target)
                self._settle()

                solve = self._solve_at_current_pointing()
                if solve is None or not solve.ok:
                    self._set_state(
                        "SETTLING",
                        "Pointage effectué (pas de mesure caméra)",
                    )
                    break

                target_ra_now = (
                    astronomy.sidereal_time_deg(now, self.observer) - target_ha
                ) % 360.0
                error = _separation_arcsec(
                    solve.ra, solve.dec, target_ra_now, target_dec
                )
                self.pointing = self._pointing_payload(
                    solve.ra, solve.dec, now, error_arcsec=error
                )
                if error <= tolerance:
                    self._set_state("GOTO", f"Centré à {error:.0f}\"")
                    break

                # Correction : l'écart mesuré est reporté sur les deux axes.
                measured_ha = astronomy.wrap180(
                    astronomy.sidereal_time_deg(now, self.observer) - solve.ra
                )
                delta_ha = astronomy.wrap180(measured_ha - target_ha)
                delta_dec = solve.dec - target_dec
                corr_ha = astronomy.wrap180(corr_ha - delta_ha)
                corr_dec -= delta_dec
                self.message = (
                    f"Correction {error:.0f}\" (essai {attempt}/{max_iterations})"
                )
                if attempt == max_iterations:
                    self._set_state(
                        "ERROR",
                        f"Erreur de pointage résiduelle de {error:.0f}\" "
                        f"(limite {tolerance:.0f}\")",
                    )
                    self._add_error(
                        "POINTING",
                        f"Erreur de pointage résiduelle de {error:.0f}\".",
                    )
                    return

            self._start_tracking()
            if self.session.active:
                self._set_state("SESSION", f"Suivi de {entry.name}")
            else:
                self._set_state("TRACKING", f"Suivi de {entry.name}")
            self._clear_error("POINTING")
        except (ServiceError, LinkError, MotorError) as exc:
            self._fail("GOTO", str(exc))

    def _execute_move(self, mech_target: tuple[float, float]) -> None:
        current = self._fresh_mech()
        steps_from = self.geometry.mech_to_steps(*current) if current else (0, 0)
        steps_to = self.geometry.mech_to_steps(*mech_target)
        duration = self.geometry.slew_duration_s(steps_from, steps_to)
        frame = self.motor.move(
            steps_to[0],
            steps_to[1],
            axis_mask=p.AXIS_BOTH,
            max_rate=self.config.mount.ad.max_rate_steps_s,
            accel=self.config.mount.ad.accel_steps_s2,
            ttl_ms=1000,
            timeout=duration + self.config.mount.move_timeout_margin_s,
        )
        _mask, _pa, _pd, result = p.decode_move_done(frame.payload)
        if result == p.RESULT_LINK_LOST:
            raise ServiceError("LINK", "Mouvement interrompu : liaison perdue.", 503)
        if result == p.RESULT_LIMIT:
            raise ServiceError("LIMIT", "Butée logicielle atteinte pendant le mouvement.", 422)
        if result == p.RESULT_DRIVER:
            raise ServiceError("INTERNAL", "Défaut driver pendant le mouvement.", 503)
        if result == p.RESULT_STOPPED:
            raise ServiceError("BUSY", "Mouvement interrompu.", 409)

    def _settle(self) -> None:
        time.sleep(self.config.mount.settle_time_s)

    def _check_link(self) -> None:
        if not self.motor.linked:
            raise LinkError("liaison moteur perdue")

    # ==================================================================
    # caméra et plate solving
    # ==================================================================
    def _fresh_mech(self) -> tuple[float, float] | None:
        """Position mécanique à l'instant présent.

        La télémétrie périodique peut dater de 200 ms ; à 25°/s cela
        représenterait plusieurs degrés d'erreur au moment de la pose.
        On demande donc un STATUS juste avant la mesure.
        """
        try:
            self.motor.get_status()
        except (LinkError, MotorError):
            pass
        return self._mech_now()

    def _capture(self, exposure_s: float | None = None) -> RawFrame:
        exposure = exposure_s or self.config.camera.solve_exposure_s
        now = self.now()
        mech = self._fresh_mech() or (0.0, 0.0)
        lst = astronomy.sidereal_time_deg(now, self.observer)
        est_ha, est_dec = self.model.mech_to_true(*mech)
        commanded_ra = (lst - est_ha) % 360.0

        if self.sim and self.truth is not None:
            true_ha, true_dec = self.truth.mech_to_true(*mech)
            true_ra = (lst - true_ha) % 360.0
            rotation = SIM_CAMERA_ROTATION_DEG + 1.5 * math.sin(math.radians(est_ha))
        else:
            true_ra, true_dec = commanded_ra, est_dec
            rotation = 0.0

        return self.camera.capture(
            exposure,
            commanded_ra,
            est_dec,
            true_ra,
            true_dec,
            rotation,
        )

    def _solve_at_current_pointing(self) -> SolveResult | None:
        try:
            frame = self._capture(self.config.camera.solve_exposure_s)
        except Exception as exc:  # noqa: BLE001 - caméra absente ou en erreur
            self._add_error("NO_CAMERA", f"Acquisition impossible : {exc}")
            return None
        return self._solve_frame(frame)

    def _solve_frame(self, frame: RawFrame) -> SolveResult:
        """Mesure une image déjà prise, sans nouvelle pose."""
        result = self.solver.solve(frame)
        if not result.ok:
            self._solve_failures += 1
            self._add_error(
                "PLATESOLVE",
                f"Plate solving : {result.error or 'échec'}",
            )
        else:
            self._solve_failures = 0
            self._clear_error("PLATESOLVE")
        if result.stars == 0 and frame.stars_px is not None:
            result.stars = int(len(frame.stars_px))
        setattr(result, "at", astronomy.iso_utc(self.now()))
        self.last_solve = result
        self._last_solve_mono = time.monotonic()
        return result

    def _solve_due(self) -> bool:
        """Au plus une mesure par `SOLVE_MIN_GAP_S`, même en poses courtes."""
        return time.monotonic() - self._last_solve_mono >= SOLVE_MIN_GAP_S

    # ==================================================================
    # suivi
    # ==================================================================
    def _sidereal_msteps(self) -> int:
        rate_deg_s = astronomy.SIDEREAL_RATE_DEG_S
        return int(round(rate_deg_s * self.geometry.config.ad.steps_per_deg * 1000))

    def _start_tracking(self) -> None:
        try:
            self.motor.set_track(self._sidereal_msteps(), self._dec_rate_msteps)
            self._tracking = True
        except (LinkError, MotorError) as exc:
            self._add_error("LINK", f"Suivi impossible : {exc}")
            self._tracking = False
        self._start_monitor()

    def _stop_tracking(self) -> None:
        self._monitor_stop.set()
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=2.0)
        if self._tracking:
            try:
                self.motor.stop_track()
            except (LinkError, MotorError):
                pass
        self._tracking = False

    def _start_monitor(self) -> None:
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, name="tracking-monitor", daemon=True
        )
        self._monitor_thread.start()

    def _monitor_loop(self) -> None:
        period = 8.0
        while not self._monitor_stop.wait(period):
            # En session, la mesure réutilise une pose scientifique : le fil
            # de fond s'arrête pour ne pas demander deux poses à la fois.
            if self.state_name != "TRACKING":
                continue
            try:
                self._measure_and_correct()
            except (LinkError, MotorError) as exc:
                self._add_error("LINK", str(exc))

    def _measure_and_correct(
        self, frame: RawFrame | None = None, session: bool = False
    ) -> float | None:
        """Écart de pointage mesuré, puis correction selon le mode.

        `frame` réutilise une image déjà prise (une pose scientifique sur
        deux) au lieu d'une pose dédiée. En session, une petite erreur est
        recadrée après l'image, sans la jeter ; au-delà de
        `max_center_error_arcsec`, la mesure est seulement rendue : la
        session jette l'image et repointe le champ.
        """
        solve = (
            self._solve_frame(frame)
            if frame is not None
            else self._solve_at_current_pointing()
        )
        if self.selected is None and self.aim is None:
            return None
        if solve is None or not solve.ok:
            return None
        now = self.now()
        coord = (
            astronomy.equatorial(*self.aim)
            if self.aim is not None
            else self.catalog.coord(self.selected, now, self.observer)
        )
        ra_app, dec_app = astronomy.apparent_radec(coord, now)
        error = _separation_arcsec(solve.ra, solve.dec, ra_app, dec_app)
        self.pointing = self._pointing_payload(
            solve.ra, solve.dec, now, error_arcsec=error
        )

        limit = self.config.safety.max_center_error_arcsec
        if error <= limit:
            if self.session.paused and self.session.pause_reason == "POINTING":
                self.session.paused = False
                self.session.pause_reason = None
            if session and error > self.config.safety.correct_error_arcsec:
                # Image gardée : on recadre seulement entre deux poses.
                self._apply_recenter(solve, ra_app, dec_app, now)
            return error

        if session:
            return error

        if self.session.active and not self.session.paused:
            self.session.paused = True
            self.session.pause_reason = "POINTING"
            self.message = f"Acquisition suspendue : erreur {error:.0f}\""

        self._apply_recenter(solve, ra_app, dec_app, now)
        return error

    def _apply_recenter(self, solve, ra_app: float, dec_app: float, now) -> None:
        """Déplace la monture de l'écart mesuré, puis reprend le suivi."""
        target_ha = astronomy.wrap180(
            astronomy.sidereal_time_deg(now, self.observer) - ra_app
        )
        measured_ha = astronomy.wrap180(
            astronomy.sidereal_time_deg(now, self.observer) - solve.ra
        )
        current = self._mech_now()
        if current is None:
            return
        correction = (
            astronomy.wrap180(current[0] + astronomy.wrap180(target_ha - measured_ha)),
            current[1] + (dec_app - solve.dec),
        )
        self._tracking = False
        try:
            self.motor.stop_track()
        except (LinkError, MotorError):
            pass
        self._execute_move(correction)
        self._settle()
        self._start_tracking()

    # ==================================================================
    # alignement
    # ==================================================================
    def align_action(self, action: str, stars: int = 2, object_id: str | None = None) -> dict:
        action = (action or "").strip().lower()
        if action == "start":
            return self._align_start(stars)
        if action == "point":
            return self._align_point(object_id)
        if action == "cancel":
            self._align_cancel()
            return {"ok": True}
        raise ServiceError("BAD_REQUEST", f"Action d'alignement inconnue : {action}")

    def _align_start(self, stars: int) -> dict:
        n = int(stars) if stars in (1, 2, 3) else 2
        if not self.homed:
            raise ServiceError("NOT_HOMED", "Référencer les axes avant l'alignement.", 409)
        if not self.site_valid:
            raise ServiceError("NO_SITE", "Position géographique inconnue.")
        if self.busy:
            raise ServiceError("BUSY", "Une séquence est déjà en cours.", 409)

        with self._lock:
            self.align = AlignState(active=True, step=1, stars_total=n)
            self.model = PointingModel()
        first = self._next_align_star()
        if first is None:
            self.align.active = False
            raise ServiceError(
                "UNAVAILABLE_TARGET", "Aucune étoile d'alignement visible."
            )
        self._align_goto(first)
        return {"ok": True, "align": self._align_payload(), "system": self.state()["system"]}

    def _align_goto(self, entry: CatalogEntry) -> None:
        self._op_stop.clear()
        self._op_thread = threading.Thread(
            target=self._goto_task, args=(entry,), name="op-align-goto", daemon=True
        )
        with self._lock:
            self.selected = entry
            self.align.star = {"id": entry.id, "name": entry.name}
            self.state_name = "ALIGN"
            self.message = (
                f"Alignement {self.align.step}/{self.align.stars_total} : "
                f"centrer {entry.name}"
            )
        self._op_thread.start()

    def _next_align_star(self) -> CatalogEntry | None:
        now = self.now()
        sun_pos = astronomy.sun_pos(now, self.observer)
        candidates: list[tuple[float, CatalogEntry]] = []
        for entry in self.catalog.search("", "star", limit=60):
            # Les étoiles trop proches du pôle sont écartées : le modèle de
            # pointage y perd sa linéarité (tan δ) et l'alignement serait
            # moins bien conditionné.
            if entry.dec is None or abs(entry.dec) > 70.0:
                continue
            coord = self.catalog.coord(entry, now, self.observer)
            alt, _az = astronomy.to_altaz(coord, now, self.observer)
            if alt < max(25.0, self.config.safety.min_altitude_deg + 15.0):
                continue
            if astronomy.separation(astronomy.apparent(coord, now), sun_pos) < 30.0:
                continue
            candidates.append((alt, entry))
        candidates.sort(key=lambda item: -item[0])
        used = set(self.align.used_ids)
        for _alt, entry in candidates:
            if entry.id not in used:
                return entry
        return candidates[0][1] if candidates else None

    def _align_point(self, object_id: str | None) -> dict:
        if not self.align.active:
            raise ServiceError("BAD_REQUEST", "Aucun alignement en cours.", 409)
        entry = self.catalog.get(object_id) if object_id else None
        if entry is None:
            star = self.align.star
            entry = self.catalog.get(star["id"]) if star else None
        if entry is None:
            raise ServiceError("BAD_REQUEST", "Étoile d'alignement inconnue.")

        current = self._mech_now()
        if current is None:
            raise ServiceError("LINK", "Position mécanique inconnue.", 503)
        now = self.now()
        coord = self.catalog.coord(entry, now, self.observer)
        ra_app, dec_app = astronomy.apparent_radec(coord, now)
        ha_true = astronomy.wrap180(
            astronomy.sidereal_time_deg(now, self.observer) - ra_app
        )
        self.align.measurements.append(
            Measurement(
                ha_true_deg=ha_true,
                dec_true_deg=dec_app,
                ha_mech_deg=current[0],
                dec_mech_deg=current[1],
            )
        )
        with self._lock:
            if entry.id not in self.align.used_ids:
                self.align.used_ids.append(entry.id)

        if len(self.align.measurements) >= self.align.stars_total:
            try:
                rms = self.model.fit(self.align.measurements, self.align.stars_total)
            except ValueError as exc:
                raise ServiceError("INTERNAL", f"Alignement impossible : {exc}") from exc
            self.align.rms_arcsec = rms
            self.align.active = False
            self.align.star = None
            self.align.step = self.align.stars_total
            self._set_state(
                "IDLE",
                f"Alignement terminé ({self.align.stars_total} étoiles, "
                f"résidu {rms:.0f}\")",
            )
            self._clear_error("ALIGN")
        else:
            self.align.step += 1
            nxt = self._next_align_star()
            if nxt is None:
                raise ServiceError(
                    "UNAVAILABLE_TARGET", "Aucune étoile d'alignement visible."
                )
            self._align_goto(nxt)
        return {
            "ok": True,
            "align": self._align_payload(),
            "system": self.state()["system"],
        }

    def _align_cancel(self) -> None:
        self._stop_tracking()
        if self.busy:
            self._op_stop.set()
        with self._lock:
            self.align = AlignState()
            self._set_state("IDLE", "Alignement annulé")

    def _align_payload(self) -> dict:
        return {
            "active": self.align.active,
            "step": self.align.step,
            "stars_total": self.align.stars_total,
            "star": self.align.star,
            "rms_arcsec": None
            if self.align.rms_arcsec is None
            else round(self.align.rms_arcsec, 1),
        }

    # ==================================================================
    # session d'acquisition
    # ==================================================================
    def session_action(
        self,
        action: str,
        object_id: str | None = None,
        exposure_s: float | None = None,
        zone: list | None = None,
    ) -> dict:
        action = (action or "").strip().lower()
        if action == "start":
            self._session_start(object_id, exposure_s, zone)
        elif action == "stop":
            self._stop_session()
        else:
            raise ServiceError("BAD_REQUEST", f"Action de session inconnue : {action}")
        return {"ok": True, "session": self.state()["session"]}

    def _session_start(
        self,
        object_id: str | None,
        exposure_s: float | None,
        zone: list | None = None,
    ) -> None:
        entry = self.catalog.get(object_id) if object_id else self.selected
        if entry is None:
            raise ServiceError("BAD_REQUEST", "Sélectionner une cible avant la session.")
        if self.session.active:
            raise ServiceError("BUSY", "Une session est déjà active.", 409)
        if not self.homed or not self._motor_link_ok():
            raise ServiceError("NOT_HOMED", "Monture non prête (référencement/liaison).", 409)

        exposure = float(exposure_s or self.config.camera.exposure_s)
        if not (0.1 <= exposure <= 600.0):
            raise ServiceError("BAD_REQUEST", "Durée de pose hors limites (0,1 à 600 s).")

        now = self.now()
        corners = self._parse_zone(zone)
        if corners is None:
            # Zone automatique : le rectangle du catalogue qui englobe l'objet.
            corners = self._target_zone(entry, now)

        patches, cols, rows = self._zone_patches(corners)

        # Le centre de la zone doit être observable : la session ne s'ouvre
        # pas sur un objet déjà sous l'horizon ou dans la zone solaire. Les
        # bords sont vérifiés champ par champ au moment du pointage.
        ra_c, dec_c = _zone_centre(corners)
        verdict = safety.check_target(
            astronomy.equatorial(ra_c, dec_c), now, self.observer, self.config.safety
        )
        if not verdict.allowed:
            raise ServiceError(
                verdict.code or "UNAVAILABLE_TARGET", verdict.message, 422
            )

        budget_s, deadline_reason = self._session_budget(corners, now)
        frames_per_patch = self._frames_per_patch(budget_s, len(patches), exposure)

        directory = (self.session.directory or Path("images")) / entry.id
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ServiceError("STORAGE", f"Écriture impossible : {exc}", 503) from exc

        with self._lock:
            self.session.active = True
            self.session.paused = False
            self.session.pause_reason = None
            self.session.target_id = entry.id
            self.session.exposure_s = exposure
            self.session.frames = 0
            self.session.directory = directory
            self.session.started_at = astronomy.iso_utc(now)
            self.session.zone = [
                [round(corners[0][0], 4), round(corners[0][1], 4)],
                [round(corners[1][0], 4), round(corners[1][1], 4)],
            ]
            self.session.patch_cols = cols
            self.session.patch_rows = rows
            self.session.patch_total = len(patches)
            self.session.patch_index = 0
            self.session.patch_frames = 0
            self.session.frames_per_patch = frames_per_patch
            self.session.deadline_unix = float(now.unix + budget_s)
            self.session.deadline_reason = deadline_reason
            self.session.end_reason = None
            self._patches = patches
            self.aim = None
            self.selected = entry
        if not self._tracking:
            self._start_tracking()
        self._session_stop.clear()
        self._session_thread = threading.Thread(
            target=self._mosaic_loop, args=(entry,), name="acquisition", daemon=True
        )
        self._session_thread.start()
        self._set_state("SESSION", f"Acquisition sur {entry.name}")

    def _stop_session(self) -> None:
        self._session_stop.set()
        if self._session_thread and self._session_thread.is_alive():
            self._session_thread.join(timeout=5.0)
        with self._lock:
            self.session.active = False
            self.session.paused = False
            self.session.pause_reason = None
            self.session.end_reason = "arrêt par l'utilisateur"
        self._set_state("TRACKING" if self._tracking else "IDLE", "Session arrêtée")

    # -- planification de la mosaïque --------------------------------
    def _parse_zone(self, zone: list | None) -> list[tuple[float, float]] | None:
        """Deux coins opposés `[[AD, DEC], [AD, DEC]]`, en degrés ICRS."""
        if zone is None:
            return None
        if not isinstance(zone, (list, tuple)) or len(zone) != 2:
            raise ServiceError(
                "BAD_REQUEST", "Zone invalide : deux coins [AD, DEC] attendus."
            )
        corners: list[tuple[float, float]] = []
        for corner in zone:
            if not isinstance(corner, (list, tuple)) or len(corner) != 2:
                raise ServiceError(
                    "BAD_REQUEST", "Zone invalide : chaque coin vaut [AD, DEC]."
                )
            try:
                ra = float(corner[0])
                dec = float(corner[1])
            except (TypeError, ValueError) as exc:
                raise ServiceError(
                    "BAD_REQUEST", "Zone invalide : coordonnées non numériques."
                ) from exc
            if not (math.isfinite(ra) and math.isfinite(dec)):
                raise ServiceError("BAD_REQUEST", "Zone invalide : valeur non finie.")
            if not 0.0 <= ra < 360.0:
                raise ServiceError("BAD_REQUEST", "Ascension droite hors 0–360°.")
            if not -89.0 <= dec <= 89.0:
                raise ServiceError("BAD_REQUEST", "Déclinaison hors ±89°.")
            corners.append((ra, dec))
        return corners

    def _zone_patches(
        self, corners: list[tuple[float, float]]
    ) -> tuple[list[dict], int, int]:
        """Grille qui couvre la zone, sans choix manuel du découpage.

        La zone est le rectangle aligné sur AD/DEC défini par ses deux coins
        opposés. Le nombre de colonnes et de lignes découle du champ du
        capteur et du recouvrement : le CM4 choisit seul le découpage.
        """
        ra1, dec1 = corners[0]
        ra2, dec2 = corners[1]
        ra0, dec0 = _zone_centre(corners)
        cos_dec = max(0.2, math.cos(math.radians(dec0)))
        width_arcsec = abs(astronomy.wrap180(ra2 - ra1)) * 3600.0 * cos_dec
        height_arcsec = abs(dec2 - dec1) * 3600.0

        factor = 1.0 - min(0.5, max(0.0, self.config.mosaic.overlap))
        fov_x = self.config.optics.fov_width_deg * 3600.0
        fov_y = self.config.optics.fov_height_deg * 3600.0
        step_x = fov_x * factor
        step_y = fov_y * factor
        cols = 1 + math.ceil(max(0.0, width_arcsec - fov_x) / step_x - 1e-9)
        rows = 1 + math.ceil(max(0.0, height_arcsec - fov_y) / step_y - 1e-9)
        if cols * rows > self.config.mosaic.max_patches:
            raise ServiceError(
                "BAD_REQUEST",
                f"Zone trop grande : {cols} × {rows} = {cols * rows} champs, "
                f"{self.config.mosaic.max_patches} au plus : objet trop grand.",
            )

        patches: list[dict] = []
        for row in range(rows):
            # Sens alterné : le parcours revient sur ses pas et raccourcit
            # les déplacements entre patchs voisins.
            columns = range(cols) if row % 2 == 0 else range(cols - 1, -1, -1)
            for col in columns:
                x_arcsec = (col - (cols - 1) / 2.0) * step_x
                y_arcsec = (row - (rows - 1) / 2.0) * step_y
                patches.append(
                    {
                        "index": len(patches) + 1,
                        "col": col + 1,
                        "row": row + 1,
                        "ra": (ra0 + x_arcsec / 3600.0 / cos_dec) % 360.0,
                        "dec": max(-89.0, min(89.0, dec0 + y_arcsec / 3600.0)),
                        "offset_arcsec": [round(x_arcsec, 1), round(y_arcsec, 1)],
                    }
                )
        return patches, cols, rows

    def _session_budget(
        self, corners: list[tuple[float, float]], now: Time
    ) -> tuple[float, str]:
        """Secondes exploitables avant le coucher ou le lever du Soleil.

        La limite la plus proche sur les deux coins et le centre gagne : dès
        qu'un bord de la zone descend sous l'horizon, la session s'arrête.
        La durée est ensuite partagée entre les champs.
        """
        lst = astronomy.sidereal_time_deg(now, self.observer)
        points = [corners[0], corners[1], _zone_centre(corners)]
        options: list[tuple[float, str]] = []
        for ra, dec in points:
            pos = astronomy.apparent(astronomy.equatorial(ra, dec), now)
            horizon_min = astronomy.next_horizon_crossing_minutes(
                astronomy.wrap180(lst - pos.ra),
                pos.dec,
                self.observer.lat_deg,
                max(0.0, self.config.safety.min_altitude_deg),
            )
            if horizon_min is not None:
                options.append((horizon_min * 60.0, "cible sous l'horizon"))
        sunrise_min = astronomy.next_sunrise_minutes(
            now, self.observer, self.config.mosaic.sun_stop_alt_deg
        )
        if sunrise_min is not None:
            options.append((sunrise_min * 60.0, "Soleil levé"))
        if not options:
            # Objet circumpolaire et nuit polaire : aucune limite proche.
            return 3600.0, "durée de repli (1 h)"
        budget_s, reason = min(options, key=lambda item: item[0])
        return max(1.0, budget_s), reason

    def _minutes_left(self, now: Time) -> float | None:
        if self.session.deadline_unix is None:
            return None
        return round(max(0.0, self.session.deadline_unix - float(now.unix)) / 60.0, 1)

    def _deadline_reached(self) -> bool:
        deadline = self.session.deadline_unix
        return deadline is not None and float(self.now().unix) >= deadline

    def _finish_session(self, reason: str) -> None:
        with self._lock:
            self.session.active = False
            self.session.paused = False
            self.session.pause_reason = None
            self.session.end_reason = reason
        self._set_state(
            "TRACKING" if self._tracking else "IDLE",
            f"Session terminée : {reason}",
        )

    # -- boucles d'acquisition ---------------------------------------
    def _record_frame(
        self,
        entry: CatalogEntry,
        label: str | None = None,
        extra: dict | None = None,
    ) -> RawFrame:
        frame = self._capture(self.session.exposure_s)
        raw_path, meta_path = write_raw_frame(
            frame,
            self.session.directory or Path("images"),
            entry.id,
            self.session.frames + 1,
            {
                "lat": self.observer.lat_deg,
                "lon": self.observer.lon_deg,
                "height_m": self.observer.height_m,
            },
            label=label,
            extra=extra,
        )
        self.session.frames += 1
        self.session.patch_frames += 1
        self.session.last_frame = {
            "file": raw_path.name,
            "target": entry.id,
            "at": astronomy.iso_utc(self.now()),
            "exposure_s": self.session.exposure_s,
            "bytes": raw_path.stat().st_size,
            "meta": meta_path.name,
            "patch": self.session.patch_index or None,
        }
        return frame

    def _discard_last_frame(self) -> None:
        """Jette l'image d'un pointage raté : fichiers et compteurs."""
        info = self.session.last_frame
        directory = self.session.directory
        if not info or directory is None:
            return
        for name in (info.get("file"), info.get("meta")):
            if name:
                (directory / name).unlink(missing_ok=True)
        with self._lock:
            self.session.frames = max(0, self.session.frames - 1)
            self.session.patch_frames = max(0, self.session.patch_frames - 1)
            self.session.last_frame = None

    def _mosaic_loop(self, entry: CatalogEntry) -> None:
        """Acquisition par passages alternés sur les champs.

        Le temps restant avant le coucher ou le lever du Soleil a été divisé
        au démarrage : chaque champ reçoit le même nombre de poses. Ce nombre
        est réparti en plusieurs passages sur la grille, dans un ordre
        alterné : une météo qui change en cours de session ne laisse pas de
        cases plus claires que d'autres.
        """
        patches = list(self._patches)
        total = len(patches)
        if total == 0:
            return
        stop_reason: str | None = None

        for count in self._passes(max(1, self.session.frames_per_patch)):
            for patch in patches:
                if self._session_stop.is_set():
                    return
                if self._deadline_reached():
                    stop_reason = self.session.deadline_reason or "temps écoulé"
                    break

                index = int(patch["index"])
                self.session.patch_index = index
                self.session.patch_frames = 0
                self.message = f"Mosaïque {index}/{total} : pointage"
                extra = {
                    "patch": {
                        "index": index,
                        "total": total,
                        "row": patch["row"],
                        "col": patch["col"],
                        "cols": self.session.patch_cols,
                        "rows": self.session.patch_rows,
                        "offset_arcsec": patch["offset_arcsec"],
                    }
                }

                self._goto_task(entry, aim=(patch["ra"], patch["dec"]))
                if self.state_name == "ERROR":
                    self.session.paused = True
                    self.session.pause_reason = "POINTING"
                    return

                while self.session.patch_frames < count:
                    if self._session_stop.is_set():
                        return
                    if self.session.paused:
                        time.sleep(0.3)
                        continue
                    if self._deadline_reached():
                        stop_reason = self.session.deadline_reason or "temps écoulé"
                        break
                    try:
                        frame = self._record_frame(
                            entry, label=f"{entry.id}_p{index}", extra=extra
                        )
                        if (
                            frame is not None
                            and self.session.patch_frames % 2 == 0
                            and self._solve_due()
                        ):
                            error = self._measure_and_correct(
                                frame, session=True
                            )
                            too_far = (
                                error is not None
                                and error
                                > self.config.safety.max_center_error_arcsec
                            )
                            # Un échec répété du plate solving vaut erreur de
                            # pointage : le champ n'est plus dans le ciel prévu.
                            blind = (
                                error is None
                                and self._solve_failures
                                >= SOLVE_FAILURE_LIMIT
                            )
                            if too_far or blind:
                                # Image prise à côté : on la jette, on
                                # recadre le champ et on la reprend.
                                self._discard_last_frame()
                                self._goto_task(
                                    entry, aim=(patch["ra"], patch["dec"])
                                )
                                if self.state_name == "ERROR":
                                    self.session.paused = True
                                    self.session.pause_reason = "POINTING"
                                    return
                                self.message = (
                                    f"Image jetée : erreur de pointage "
                                    f"{error:.0f}\u2033, champ recadré"
                                    if too_far
                                    else "Image jetée : plate solving "
                                    "échoué, champ recadré"
                                )
                                continue
                        self.message = (
                            f"Mosaïque {index}/{total} · "
                            f"{self.session.patch_frames}/{count} images"
                        )
                    except ServiceError as exc:
                        self.session.paused = True
                        self.session.pause_reason = exc.code
                        self._add_error(exc.code, exc.message)
                    except Exception as exc:  # noqa: BLE001 - la boucle doit survivre
                        self.session.paused = True
                        self.session.pause_reason = "STORAGE"
                        self._add_error("STORAGE", f"Acquisition interrompue : {exc}")
                        time.sleep(0.5)
                if stop_reason:
                    break
            if stop_reason:
                break

        if self._session_stop.is_set():
            return
        self._finish_session(stop_reason or "acquisition terminée")

    def list_frames(self, limit: int = 20) -> list[dict]:
        base = self.session.directory
        if base is None or not base.exists():
            return []
        frames = sorted(
            (p for p in base.rglob("*.raw10") if p.is_file()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )[: max(1, min(int(limit), 100))]
        result = []
        for path in frames:
            stat = path.stat()
            result.append(
                {
                    "file": path.name,
                    "target": path.parent.name,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
                    "exposure_s": self.session.exposure_s,
                    "bytes": stat.st_size,
                }
            )
        return result

    # ==================================================================
    # sécurité et arrêt
    # ==================================================================
    def abort(self) -> None:
        self._op_stop.set()
        if self._op_thread and self._op_thread.is_alive():
            self._op_thread.join(timeout=5.0)
        self._stop_tracking()
        try:
            self.motor.stop(p.AXIS_BOTH)
        except (LinkError, MotorError):
            pass
        if self.session.active:
            self.session.paused = True
            self.session.pause_reason = "ABORT"
        self._set_state("IDLE", "Séquence interrompue")

    def estop(self, action: str) -> None:
        action = (action or "engage").lower()
        if action == "engage":
            try:
                self.motor.emergency_stop()
            except (LinkError, MotorError) as exc:
                raise ServiceError("LINK", f"Arrêt d'urgence : {exc}", 503) from exc
            self._stop_tracking()
            if self.session.active:
                self.session.paused = True
                self.session.pause_reason = "ESTOP"
            self._set_state("ESTOP", "ARRÊT D'URGENCE ENGAGÉ")
        elif action == "clear":
            try:
                self.motor.clear_estop()
            except (LinkError, MotorError) as exc:
                raise ServiceError("LINK", f"Réarmement impossible : {exc}", 503) from exc
            self._clear_error("ESTOP")
            self._set_state("IDLE", "Arrêt d'urgence réarmé — référencement requis")
        else:
            raise ServiceError("BAD_REQUEST", "Action inconnue (engage ou clear).")

    def _fail(self, state: str, message: str) -> None:
        self._set_state("ERROR", message)
        self._add_error("INTERNAL", message)

    # ==================================================================
    # arrêt du service
    # ==================================================================
    def close(self) -> None:
        self._session_stop.set()
        self._monitor_stop.set()
        self._op_stop.set()
        try:
            self.motor.stop(p.AXIS_BOTH)
            self.motor.stop_track()
        except (LinkError, MotorError):
            pass
        self.motor.close()
        if self.motor_device is not None:
            self.motor_device.stop()
        camera_close = getattr(self.camera, "close", None)
        if callable(camera_close):
            camera_close()


# ----------------------------------------------------------------------
def _zone_centre(corners: list[tuple[float, float]]) -> tuple[float, float]:
    """Centre du rectangle défini par deux coins opposés (AD, DEC)."""
    ra1, dec1 = corners[0]
    ra2, dec2 = corners[1]
    ra = (ra1 + astronomy.wrap180(ra2 - ra1) / 2.0) % 360.0
    return ra, (dec1 + dec2) / 2.0


def _separation_arcsec(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    from .platesolve import great_circle_arcsec

    return great_circle_arcsec(ra1, dec1, ra2, dec2)
