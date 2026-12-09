"""Chaîne complète en simulation : référencement, GoTo, suivi, acquisition.

Ces tests utilisent le vrai service, le vrai protocole TSP1 et le contrôleur
moteur simulé ; seul le matériel (UART, capteur) est remplacé.
"""

from __future__ import annotations

import time

import numpy as np
import pytest
from astropy.time import Time

from telescope import astronomy
from telescope.camera import pack_raw10, unpack_raw10
from telescope.config import Config
from telescope.service import ServiceError, TelescopeService

FIXED_TIME = Time("2026-01-15T22:00:00", scale="utc")


def wait_until(predicate, timeout: float = 60.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def make_config(tmp_path) -> Config:
    config = Config()
    config.camera.exposure_s = 0.5
    config.camera.solve_exposure_s = 0.5
    config.storage.root = str(tmp_path / "images")
    config.mount.settle_time_s = 0.05
    for axis in (config.mount.ad, config.mount.dec):
        axis.max_rate_steps_s = 40000
        axis.accel_steps_s2 = 60000
    config.site.lat = 45.0
    config.site.lon = 5.0
    config.site.height_m = 300.0
    config.site.valid = True
    config.site.source = "config"
    return config


@pytest.fixture()
def service(tmp_path):
    svc = TelescopeService(
        make_config(tmp_path),
        sim=True,
        storage_root=tmp_path / "images",
        clock=lambda: FIXED_TIME,
    )
    assert wait_until(lambda: svc.motor.status is not None, 5.0)
    yield svc
    svc.close()


def highest_target(svc: TelescopeService):
    best = None
    for entry in svc.catalog.search("", limit=200):
        if entry.category in ("planet", "moon"):
            continue
        coord = svc.catalog.coord(entry, FIXED_TIME, svc.observer)
        alt, _ = astronomy.to_altaz(coord, FIXED_TIME, svc.observer)
        if best is None or alt > best[0]:
            best = (alt, entry)
    assert best is not None
    return best[1], best[0]


def test_link_and_initial_state(service):
    state = service.state()
    assert state["system"]["state"] in ("IDLE", "BOOT")
    assert state["system"]["link"]["motor"] == "ok"
    assert state["system"]["homed"] is False
    assert state["mount"]["ad"]["steps"] == 0 or isinstance(
        state["mount"]["ad"]["steps"], int
    )
    assert state["camera"]["present"] is True
    assert state["platesolve"]["solver"] == "sim"


def test_state_pointing_altaz_matches_astropy(service):
    """Garde-fou : l'altitude affichée doit rester exacte.

    Une version antérieure mélangeait temps sidéral apparent et angle horaire
    de rotation terrestre, ce qui décalait l'affichage de ~0,3° (équation des
    origines) : invisible dans les tests de pointage, visible à l'écran.
    """
    service.home()
    assert wait_until(lambda: service.state_name in ("IDLE", "ERROR"), 40.0)
    pointing = service.state()["pointing"]
    assert pointing["source"] == "model"
    # L'AD du payload est une position apparente (CIRS) : la comparer via une
    # coordonnée ICRS réintroduirait 0,36° de précession.
    alt, az = astronomy.to_altaz(
        astronomy.cirs_coord(pointing["ra"], pointing["dec"], FIXED_TIME),
        FIXED_TIME,
        service.observer,
    )
    assert pointing["alt"] == pytest.approx(alt, abs=0.006)
    assert astronomy.wrap180(pointing["az"] - az) == pytest.approx(0.0, abs=0.006)


def test_catalog_search_and_selection(service):
    # l'utilisateur écrit « M42 », le catalogue stocke « M042 »
    assert service.select_target("M42")["id"] == "M042"
    results = service.state()
    assert results["target"]["id"] == "M042"
    assert results["target"]["name"].startswith("M42")
    with pytest.raises(ServiceError) as excinfo:
        service.select_target("OBJET-INEXISTANT")
    assert excinfo.value.code == "NOT_FOUND"


def test_set_site_invalidates_target_cache(service):
    """Changer de site doit rafraîchir altitude, visibilité et coucher."""
    service.select_target("M042")
    before = service.state()["target"]
    service.set_site({"lat": -33.9, "lon": 18.4, "height_m": 20.0, "source": "phone"})
    after = service.state()["target"]
    assert after["id"] == before["id"]
    assert abs(after["alt"] - before["alt"]) > 5.0


def test_set_site_validates_phone_time(service):
    good = service.set_site(
        {
            "lat": 43.6,
            "lon": 1.44,
            "height_m": 150,
            "utc": "2026-01-15T22:00:00Z",
            "tz_offset_min": 60,
        }
    )
    assert good["site"]["valid"] is True
    assert service.observer.lat_deg == pytest.approx(43.6)

    with pytest.raises(ServiceError) as excinfo:
        service.set_site({"lat": 43.6, "lon": 1.44, "utc": "2026-01-15T18:00:00Z"})
    assert excinfo.value.code == "BAD_REQUEST"


def test_homing_then_goto_and_tracking(service):
    service.home()
    assert wait_until(lambda: service.state_name in ("IDLE", "ERROR"), 40.0)
    assert service.state_name == "IDLE"
    assert service.homed

    entry, altitude = highest_target(service)
    assert altitude > 20.0
    service.select_target(entry.id)
    service.goto(entry.id)
    assert wait_until(
        lambda: service.state_name in ("TRACKING", "SESSION", "ERROR"), 90.0
    ), "la séquence de pointage n'a pas abouti"
    assert service.state_name == "TRACKING", service.message

    state = service.state()
    assert state["mount"]["tracking"] is True
    assert state["platesolve"]["last"]["ok"] is True
    error = state["pointing"]["error_arcsec"]
    assert error is not None and error < 25.0, f"erreur de pointage {error}\""
    assert state["mount"]["ad"]["homed"] and state["mount"]["dec"]["homed"]


def test_goto_requires_homing(service):
    entry, _ = highest_target(service)
    with pytest.raises(ServiceError) as excinfo:
        service.goto(entry.id)
    assert excinfo.value.code == "NOT_HOMED"


def test_solar_exclusion_refuses_the_sun(service):
    service.home()
    assert wait_until(lambda: service.state_name == "IDLE", 40.0)
    sun_visible = astronomy.sun_altaz(FIXED_TIME, service.observer)[0] > 5.0
    if not sun_visible:
        pytest.skip("le Soleil est sous l'horizon à l'instant simulé")
    with pytest.raises(ServiceError) as excinfo:
        service.goto("MOON")
    assert excinfo.value.code in ("SUN_EXCLUSION", "UNAVAILABLE_TARGET")


def test_acquisition_writes_raw10_originals(service):
    service.home()
    assert wait_until(lambda: service.state_name == "IDLE", 40.0)
    entry, _ = highest_target(service)
    service.goto(entry.id)
    assert wait_until(lambda: service.state_name == "TRACKING", 90.0)
    service.abort()
    assert wait_until(lambda: service.state_name == "IDLE", 20.0)

    service.session_action("start", entry.id, 0.5)
    assert wait_until(lambda: service.state()["session"]["frames"] >= 2, 60.0)
    session = service.session_action("stop")["session"]
    assert session["active"] is False
    assert session["frames"] >= 2

    directory = service.session.directory
    assert directory is not None
    raw_files = sorted(directory.glob("*.raw10"))
    assert raw_files, "aucun fichier RAW écrit"
    expected = service.config.optics.sensor_width_px * service.config.optics.sensor_height_px
    assert raw_files[0].stat().st_size == expected * 10 // 8
    sidecar = raw_files[0].with_suffix(".json")
    assert sidecar.exists()

    blob = raw_files[0].read_bytes()
    frame = unpack_raw10(
        blob,
        service.config.optics.sensor_width_px,
        service.config.optics.sensor_height_px,
    )
    assert frame.shape == (
        service.config.optics.sensor_height_px,
        service.config.optics.sensor_width_px,
    )
    assert int(frame.max()) <= 1023
    assert int(frame.max()) > 200  # des étoiles sont présentes

    frames = service.list_frames(10)
    assert frames and frames[0]["file"].endswith(".raw10")


def test_pack_raw10_uses_five_bytes_per_four_pixels():
    """Format capteur : 5 octets par 4 pixels, bits au-delà de 10 ignorés."""
    raw = np.array([0xFFFF, 0x0401, 0x0000, 0x03FF], dtype=np.uint16)
    blob = pack_raw10(raw)
    assert blob == b"\xff\xc0\x10\x03\xff"
    assert unpack_raw10(blob, 2, 2).ravel().tolist() == [1023, 1, 0, 1023]


def test_fits_work_copy_is_readable(tmp_path):
    """La copie FITS de travail s'écrit (en-têtes ASCII) et se relit."""
    from astropy.io import fits

    from telescope.camera import RawFrame, fits_work_copy

    data = np.arange(16, dtype=np.uint16).reshape(4, 4)
    frame = RawFrame(data=data, exposure_s=10.0, timestamp=0.0)
    path = fits_work_copy(frame, tmp_path / "solve.fits")
    with fits.open(path) as hdul:
        assert hdul[0].data.tolist() == data.tolist()
        assert hdul[0].header["EXPTIME"] == 10.0


def test_estop_and_clear(service):
    service.estop("engage")
    state = service.state()
    assert state["system"]["state"] == "ESTOP"
    assert service.motor.estop is True
    service.estop("clear")
    state = service.state()
    assert state["system"]["state"] == "IDLE"
    assert service.motor.estop is False


def test_alignment_improves_pointing_model(service):
    service.home()
    assert wait_until(lambda: service.state_name == "IDLE", 40.0)

    first = service.align_action("start", 2)
    assert first["align"]["active"] is True
    assert first["align"]["star"] is not None
    assert wait_until(lambda: not service.busy, 90.0)

    star_id = service.align.star["id"]
    service.align_action("point", star_id)
    assert wait_until(lambda: not service.busy, 90.0)
    second_star = service.align.star["id"]
    result = service.align_action("point", second_star)

    assert result["align"]["active"] is False
    assert service.model.is_aligned
    assert service.model.n_stars == 2
    assert service.state()["system"]["aligned"] is True
    # les deux mesures sont exactement satisfaites par un modèle à 4 paramètres
    assert service.model.rms_arcsec < 1.0
