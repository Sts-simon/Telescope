"""Configuration du télescope.

Toutes les constantes mécaniques sont ici, et uniquement ici : le firmware
(`firmware/motor/main/board.h`) doit rester cohérent avec `steps_per_deg`,
les offsets Home et les butées (voir docs/protocole-uart.md §6).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class AxisConfig:
    steps_per_deg: float = 1600.0
    home_offset_deg: float = 0.0
    min_deg: float = -180.0
    max_deg: float = 180.0
    max_rate_steps_s: int = 800
    accel_steps_s2: int = 400
    invert: bool = False


@dataclass(slots=True)
class MountConfig:
    ad: AxisConfig = field(
        default_factory=lambda: AxisConfig(min_deg=-180.0, max_deg=180.0)
    )
    dec: AxisConfig = field(
        default_factory=lambda: AxisConfig(min_deg=-95.0, max_deg=95.0)
    )
    home_rate_steps_s: int = 200
    move_timeout_margin_s: float = 60.0
    settle_time_s: float = 0.6
    goto_max_iterations: int = 3
    goto_tolerance_arcsec: float = 15.0


@dataclass(slots=True)
class OpticsConfig:
    """Newton 200 mm, focale à confirmer (lot 1)."""

    aperture_mm: float = 200.0
    focal_mm: float = 1500.0
    pixel_um: float = 1.12          # IMX219, Camera V2
    sensor_width_px: int = 3280
    sensor_height_px: int = 2464

    @property
    def plate_scale_arcsec_px(self) -> float:
        return 206264.806 * self.pixel_um * 1e-3 / self.focal_mm

    @property
    def fov_width_deg(self) -> float:
        return self.sensor_width_px * self.plate_scale_arcsec_px / 3600.0

    @property
    def fov_height_deg(self) -> float:
        return self.sensor_height_px * self.plate_scale_arcsec_px / 3600.0


@dataclass(slots=True)
class CameraConfig:
    exposure_s: float = 10.0
    gain: float = 1.0
    raw_bits: int = 10
    solve_exposure_s: float = 3.0
    solve_gain: float = 4.0


@dataclass(slots=True)
class SiteConfig:
    lat: float = 45.0
    lon: float = 5.0
    height_m: float = 300.0
    tz_offset_min: int = 60
    source: str = "default"          # default | phone | config
    valid: bool = False


@dataclass(slots=True)
class SafetyConfig:
    sun_exclusion_deg: float = 10.0
    min_altitude_deg: float = 5.0
    pointing_uncertainty_deg: float = 0.5
    max_center_error_arcsec: float = 60.0
    correct_error_arcsec: float = 5.0
    resume_error_arcsec: float = 25.0
    max_slew_samples: int = 24
    site_time_tolerance_s: float = 600.0


@dataclass(slots=True)
class MosaicConfig:
    """Découpage des grands objets en plusieurs champs (mosaïque)."""

    overlap: float = 0.2          # recouvrement entre patchs (fraction du champ)
    max_patches: int = 1024       # garde-fou (grands objets : ~780 champs)
    overhead_s: float = 8.0       # pointage + stabilisation estimés par passage
    passes: int = 4               # passages alternés sur la grille (météo)
    frame_processing_s: float = 1.1  # processeur par image sur le CM4 (mesuré)
    sun_stop_alt_deg: float = 0.0  # fin de session quand le Soleil atteint cette altitude


@dataclass(slots=True)
class LinkConfig:
    motor_port: str = "/dev/ttyAMA2"
    motor_baud: int = 115200
    web_port: str = "/dev/ttyAMA0"
    web_baud: int = 921600
    ack_timeout_s: float = 0.15
    retries: int = 3
    heartbeat_s: float = 0.5
    link_loss_s: float = 2.0


@dataclass(slots=True)
class StorageConfig:
    root: str = "images"
    keep_fits_copies: bool = False
    free_space_min_mb: int = 512


@dataclass(slots=True)
class Config:
    mount: MountConfig = field(default_factory=MountConfig)
    optics: OpticsConfig = field(default_factory=OpticsConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    site: SiteConfig = field(default_factory=SiteConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    links: LinkConfig = field(default_factory=LinkConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    mosaic: MosaicConfig = field(default_factory=MosaicConfig)
    catalog_path: str = ""

    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path | None) -> "Config":
        cfg = cls()
        if path:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            cfg = cls.from_dict(data)
        return cfg

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        cfg = cls()
        for section, values in data.items():
            if not isinstance(values, dict):
                continue
            current = getattr(cfg, section, None)
            if current is None:
                continue
            if section == "mount":
                cfg.mount = _mount_from_dict(values)
            else:
                setattr(cfg, section, replace(current, **values))
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


def _mount_from_dict(values: dict[str, Any]) -> MountConfig:
    mount = MountConfig()
    for axis_name in ("ad", "dec"):
        if axis_name in values:
            axis = getattr(mount, axis_name)
            setattr(mount, axis_name, replace(axis, **values[axis_name]))
    rest = {k: v for k, v in values.items() if k not in ("ad", "dec")}
    for key, value in rest.items():
        setattr(mount, key, value)
    return mount
