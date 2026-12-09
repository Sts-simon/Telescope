"""Mosaïque : zone définie par deux coins, découpage et partage du temps."""

from __future__ import annotations

import time

import pytest
from astropy.time import Time

from telescope import astronomy
from telescope.config import Config
from telescope.service import TelescopeService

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


def test_next_sunrise_is_a_future_time():
    observer = astronomy.Observer(45.0, 5.0, 300.0)
    alt, _ = astronomy.sun_altaz(FIXED_TIME, observer)
    assert alt < 0.0
    minutes = astronomy.next_sunrise_minutes(FIXED_TIME, observer)
    assert minutes is not None
    assert 0.0 < minutes < 24 * 60.0
    before = FIXED_TIME + ((minutes - 2.0) / 1440.0)
    after = FIXED_TIME + ((minutes + 2.0) / 1440.0)
    assert astronomy.sun_altaz(before, observer)[0] < 0.5
    assert astronomy.sun_altaz(after, observer)[0] > -0.5


def test_zone_patches_cover_the_rectangle(service):
    """Deux coins 0,3° × 0,2° : la grille calculée couvre toute la zone."""
    fov_x = service.config.optics.fov_width_deg
    fov_y = service.config.optics.fov_height_deg
    corners = [(100.0, 20.0), (100.0 + 0.3, 20.2)]
    patches, cols, rows = service._zone_patches(corners)

    assert cols * rows == len(patches)
    assert cols >= 2 and rows >= 2
    # Le pas vaut un champ moins le recouvrement.
    xs = sorted({p["offset_arcsec"][0] for p in patches})
    ys = sorted({p["offset_arcsec"][1] for p in patches})
    step_x = fov_x * 3600.0 * (1.0 - service.config.mosaic.overlap)
    assert xs[1] - xs[0] == pytest.approx(step_x, abs=0.2)
    assert ys[1] - ys[0] == pytest.approx(
        fov_y * 3600.0 * (1.0 - service.config.mosaic.overlap), abs=0.2
    )
    # Bords de la zone couverts : demi-champ au-delà du centre extrême.
    half_x = fov_x * 3600.0 / 2.0
    half_y = fov_y * 3600.0 / 2.0
    assert abs(xs[0]) + half_x >= 0.15 * 3600.0 * 0.999
    assert abs(ys[0]) + half_y >= 0.10 * 3600.0 * 0.999


def test_zone_smaller_than_one_field_is_single_patch(service):
    entry, _ = highest_target(service)
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer).icrs
    ra, dec = float(coord.ra.deg), float(coord.dec.deg)
    patches, cols, rows = service._zone_patches([(ra, dec), (ra, dec)])
    assert (cols, rows) == (1, 1)
    assert len(patches) == 1
    assert patches[0]["ra"] == pytest.approx(ra, abs=1e-6)


def test_zone_budget_uses_the_earliest_limit(service):
    entry, _ = highest_target(service)
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer).icrs
    ra, dec = float(coord.ra.deg), float(coord.dec.deg)
    zone = [(ra - 1.0, dec - 0.5), (ra + 1.0, dec + 0.5)]
    budget, reason = service._session_budget(zone, FIXED_TIME)
    assert budget > 60.0
    assert reason in ("cible sous l'horizon", "Soleil levé", "durée de repli (1 h)")


def test_frames_are_spread_over_several_passes(service):
    assert service._passes(10) == [3, 3, 2, 2]
    assert service._passes(4) == [1, 1, 1, 1]
    assert service._passes(1) == [1]
    assert sum(service._passes(10)) == 10


def test_frames_per_patch_pays_for_every_pass(service):
    service.config.mosaic.frame_processing_s = 0.0
    service.config.mosaic.passes = 1
    assert service._frames_per_patch(1000.0, 10, 10.0) == 9
    service.config.mosaic.passes = 4
    assert service._frames_per_patch(1000.0, 10, 10.0) == 6


def test_frames_per_patch_pays_for_the_image_processor(service):
    """Une pose coûte aussi le processeur d'une image sur le CM4."""
    service.config.mosaic.passes = 1
    service.config.mosaic.frame_processing_s = 1.0
    # 100 s de champ moins 8 s de pointage, 20 s par image (pose + processeur).
    assert service._frames_per_patch(1000.0, 10, 20.0) == 4


def test_mosaic_loop_alternates_between_patches(service, monkeypatch):
    """Chaque passage repasse sur tous les champs, un par un."""
    entry = service.catalog.get("M031")
    service.config.mosaic.passes = 3
    service.session.frames_per_patch = 3
    service.session.exposure_s = 0.1
    service.session.deadline_unix = None
    service.session.patch_cols = 3
    service.session.patch_rows = 1
    service.session.patch_total = 3
    service._patches = [
        {
            "index": index + 1,
            "col": index + 1,
            "row": 1,
            "ra": 10.0 + index,
            "dec": 41.0,
            "offset_arcsec": [0.0, 0.0],
        }
        for index in range(3)
    ]
    order: list[str] = []

    def record(_entry, label=None, extra=None):
        order.append(label)
        service.session.patch_frames += 1
        service.session.frames += 1

    monkeypatch.setattr(service, "_goto_task", lambda entry, aim=None: None)
    monkeypatch.setattr(service, "_record_frame", record)
    monkeypatch.setattr(service, "_measure_and_correct", lambda: None)
    monkeypatch.setattr(service, "_finish_session", lambda reason: None)

    service._mosaic_loop(entry)

    assert order == ["M031_p1", "M031_p2", "M031_p3"] * 3


def test_solve_reuses_a_frame_and_keeps_a_minimum_gap(service):
    frame = service._capture(0.1)
    service._last_solve_mono = 0.0
    assert service._solve_due() is True
    result = service._solve_frame(frame)
    assert result.ok
    assert service.last_solve is result
    assert service._solve_due() is False


def test_measure_and_correct_uses_the_given_frame(service, monkeypatch):
    """La mesure en session ne demande pas de nouvelle pose caméra."""
    entry = highest_target(service)[0]
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer).icrs
    service.selected = entry
    service.aim = (float(coord.ra.deg), float(coord.dec.deg))
    frame = service._capture(0.1)

    def refuse(*_args, **_kwargs):
        raise AssertionError("pose caméra demandée")

    monkeypatch.setattr(service, "_capture", refuse)
    monkeypatch.setattr(service, "_execute_move", lambda *a, **k: None)
    error = service._measure_and_correct(frame, session=True)
    assert error is not None


def pointing_at_the_mount(service):
    """Coordonnées du ciel vu par la caméra, pour une mesure sans écart."""
    mech = service._fresh_mech()
    true_ha, true_dec = service.truth.mech_to_true(*mech)
    lst = astronomy.sidereal_time_deg(FIXED_TIME, service.observer)
    return ((lst - true_ha) % 360.0, true_dec)


def test_small_error_is_corrected_without_discarding(service, monkeypatch):
    entry = highest_target(service)[0]
    service.selected = entry
    service.aim = pointing_at_the_mount(service)
    moves: list[object] = []
    monkeypatch.setattr(
        service, "_execute_move", lambda target: moves.append(target)
    )
    # Écart de 20" : sous la limite de 60", au-dessus de la bande de 5".
    service.truth.params[3] += 20.0 / 3600.0
    frame = service._capture(0.1)

    error = service._measure_and_correct(frame, session=True)

    assert error is not None and 5.0 < error < 60.0
    assert len(moves) == 1


def test_big_error_is_left_to_the_session(service, monkeypatch):
    entry = highest_target(service)[0]
    service.selected = entry
    service.aim = pointing_at_the_mount(service)
    moves: list[object] = []
    monkeypatch.setattr(
        service, "_execute_move", lambda target: moves.append(target)
    )
    service.truth.params[3] += 0.25
    frame = service._capture(0.1)

    error = service._measure_and_correct(frame, session=True)

    assert error is not None and error > 60.0
    assert moves == []


def test_discard_removes_the_frame_and_the_count(service, tmp_path):
    raw = tmp_path / "M031_p1_test.raw10"
    meta = tmp_path / "M031_p1_test.json"
    raw.write_bytes(b"x")
    meta.write_text("{}", encoding="utf-8")
    service.session.directory = tmp_path
    service.session.frames = 5
    service.session.patch_frames = 2
    service.session.last_frame = {"file": raw.name, "meta": meta.name}

    service._discard_last_frame()

    assert not raw.exists()
    assert not meta.exists()
    assert service.session.frames == 4
    assert service.session.patch_frames == 1
    assert service.session.last_frame is None


def test_mosaic_discards_a_frame_when_pointing_is_off(service, monkeypatch):
    entry = service.catalog.get("M031")
    service.config.mosaic.passes = 1
    service.session.frames_per_patch = 2
    service.session.exposure_s = 0.1
    service.session.deadline_unix = None
    service.session.patch_cols = 1
    service.session.patch_rows = 1
    service.session.patch_total = 1
    service._patches = [
        {
            "index": 1,
            "col": 1,
            "row": 1,
            "ra": 10.0,
            "dec": 41.0,
            "offset_arcsec": [0.0, 0.0],
        }
    ]
    order: list[str] = []
    errors = [120.0, 5.0]
    moves: list[object] = []
    discarded: list[int] = []

    def record(_entry, label=None, extra=None):
        order.append(label)
        service.session.patch_frames += 1
        service.session.frames += 1
        service.session.last_frame = {"file": "x.raw10", "meta": "x.json"}
        return object()

    def measure(frame=None, session=False):
        assert session is True
        return errors.pop(0)

    def discard():
        discarded.append(1)
        service.session.patch_frames -= 1
        service.session.frames -= 1

    monkeypatch.setattr(service, "_goto_task", lambda e, aim=None: moves.append(aim))
    monkeypatch.setattr(service, "_record_frame", record)
    monkeypatch.setattr(service, "_measure_and_correct", measure)
    monkeypatch.setattr(service, "_discard_last_frame", discard)
    monkeypatch.setattr(service, "_finish_session", lambda reason: None)

    service._mosaic_loop(entry)

    assert order == ["M031_p1"] * 3
    assert discarded == [1]
    # Un pointage au début du champ, un second après le recadrage.
    assert moves == [(10.0, 41.0), (10.0, 41.0)]


def test_repeated_solve_failure_repoints_the_field(service, monkeypatch):
    entry = service.catalog.get("M031")
    service.config.mosaic.passes = 1
    service.session.frames_per_patch = 2
    service.session.exposure_s = 0.1
    service.session.deadline_unix = None
    service.session.patch_cols = 1
    service.session.patch_rows = 1
    service.session.patch_total = 1
    service._patches = [
        {
            "index": 1,
            "col": 1,
            "row": 1,
            "ra": 10.0,
            "dec": 41.0,
            "offset_arcsec": [0.0, 0.0],
        }
    ]
    order: list[str] = []
    moves: list[object] = []
    discarded: list[int] = []
    answers = [None, 5.0]

    def record(_entry, label=None, extra=None):
        order.append(label)
        service.session.patch_frames += 1
        service.session.frames += 1
        service.session.last_frame = {"file": "x.raw10", "meta": "x.json"}
        return object()

    def measure(frame=None, session=False):
        assert session is True
        answer = answers.pop(0)
        if answer is None:
            # Deux échecs de plate solving de suite.
            service._solve_failures = 2
        else:
            service._solve_failures = 0
        return answer

    def discard():
        discarded.append(1)
        service.session.patch_frames -= 1
        service.session.frames -= 1

    monkeypatch.setattr(service, "_goto_task", lambda e, aim=None: moves.append(aim))
    monkeypatch.setattr(service, "_record_frame", record)
    monkeypatch.setattr(service, "_measure_and_correct", measure)
    monkeypatch.setattr(service, "_discard_last_frame", discard)
    monkeypatch.setattr(service, "_finish_session", lambda reason: None)

    service._mosaic_loop(entry)

    assert order == ["M031_p1"] * 3
    assert discarded == [1]
    assert moves == [(10.0, 41.0), (10.0, 41.0)]


def test_zone_rejects_invalid_corners(service):
    with pytest.raises(Exception) as excinfo:
        service._parse_zone([[10.0, 20.0]])
    assert getattr(excinfo.value, "code", "") == "BAD_REQUEST"
    with pytest.raises(Exception) as excinfo:
        service._parse_zone([[400.0, 20.0], [10.0, 20.0]])
    assert getattr(excinfo.value, "code", "") == "BAD_REQUEST"


def test_zone_accepts_large_object_above_16_patches(service):
    """Andromède (~3° × 1°) : plus de 16 champs, et la zone est acceptée."""
    patches, cols, rows = service._zone_patches([(10.0, 41.0), (13.0, 42.0)])
    assert cols * rows == len(patches)
    assert len(patches) > 16
    assert len(patches) <= service.config.mosaic.max_patches


def test_target_zone_uses_catalog_rectangle(service):
    """La zone automatique est le rectangle du catalogue, centré sur l'objet."""
    entry = service.catalog.get("M031")
    assert entry is not None and entry.width_arcmin
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer).icrs
    ra, dec = float(coord.ra.deg), float(coord.dec.deg)
    corners = service._target_zone(entry, FIXED_TIME)
    half_h = entry.height_arcmin / 120.0
    assert corners[0][1] == pytest.approx(dec - half_h, abs=1e-6)
    assert corners[1][1] == pytest.approx(dec + half_h, abs=1e-6)
    assert corners[0][0] != corners[1][0]


def test_plan_preview_matches_the_patches(service):
    entry = service.catalog.get("M031")
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer)
    plan = service._plan_preview(entry, coord, FIXED_TIME)
    corners = service._target_zone(entry, FIXED_TIME, coord)
    patches, cols, rows = service._zone_patches(corners)
    assert plan["patches"] == len(patches) > 1
    assert (plan["cols"], plan["rows"]) == (cols, rows)
    assert plan["seconds_per_patch"] > 0.0
    assert plan["frames_per_patch"] >= 1


def test_plan_seconds_include_the_image_processor(service):
    """Le temps annoncé par champ compte le processeur, pas la pose seule."""
    entry = service.catalog.get("M031")
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer)
    service.config.mosaic.frame_processing_s = 0.0
    fast = service._plan_preview(entry, coord, FIXED_TIME)
    service.config.mosaic.frame_processing_s = 2.0
    slow = service._plan_preview(entry, coord, FIXED_TIME)
    exposure = max(0.1, float(service.config.camera.exposure_s))
    assert slow["seconds_per_frame"] == pytest.approx(exposure + 2.0, abs=0.1)
    assert slow["frames_per_patch"] <= fast["frames_per_patch"]
    assert slow["seconds_per_patch"] == pytest.approx(
        slow["frames_per_patch"] * (exposure + 2.0), abs=0.2
    )


def test_plan_gives_the_session_volume(service):
    entry = service.catalog.get("M031")
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer)
    plan = service._plan_preview(entry, coord, FIXED_TIME)
    frame_bytes = service._frame_bytes()
    assert frame_bytes == 3280 * 2464 * 10 // 8
    assert plan["bytes"] == plan["frames_per_patch"] * plan["patches"] * frame_bytes
    assert plan["free_bytes"] > 0
    assert plan["storage_ok"] is True


def test_every_catalog_object_has_a_plan(service):
    for entry in service.catalog.entries.values():
        coord = service.catalog.coord(entry, FIXED_TIME, service.observer)
        plan = service._plan_preview(entry, coord, FIXED_TIME)
        assert plan is not None, entry.id
        assert plan["patches"] <= service.config.mosaic.max_patches


def test_plan_for_a_star_is_one_patch(service):
    entry = service.catalog.get("Vega")
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer)
    plan = service._plan_preview(entry, coord, FIXED_TIME)
    assert plan["patches"] == 1
    assert (plan["cols"], plan["rows"]) == (1, 1)


def test_zone_rejects_oversized_area(service):
    # Une zone de 90° × 80° dépasse le plafond de champs.
    with pytest.raises(Exception) as excinfo:
        service._zone_patches([(100.0, 10.0), (190.0 - 360.0, 90.0)])
    assert getattr(excinfo.value, "code", "") == "BAD_REQUEST"
    with pytest.raises(Exception) as excinfo:
        service._zone_patches([(100.0, 10.0), (130.0, 40.0)])
    assert getattr(excinfo.value, "code", "") == "BAD_REQUEST"


def test_zone_session_splits_frames_between_patches(service):
    service.home()
    assert wait_until(lambda: service.state_name == "IDLE", 40.0)
    entry, _ = highest_target(service)
    coord = service.catalog.coord(entry, FIXED_TIME, service.observer).icrs
    ra, dec = float(coord.ra.deg), float(coord.dec.deg)
    zone = [[ra - 0.15, dec - 0.10], [ra + 0.15, dec + 0.10]]

    service.session_action("start", entry.id, 0.5, zone=zone)
    assert wait_until(lambda: service.state()["session"]["frames"] >= 2, 90.0)
    session = service.state()["session"]
    assert session["zone"] == [
        [round(zone[0][0], 4), round(zone[0][1], 4)],
        [round(zone[1][0], 4), round(zone[1][1], 4)],
    ]
    assert session["patch_total"] > 1
    assert session["patch_index"] == 1
    assert session["patch_frames"] >= 2
    assert session["frames_per_patch"] >= 2
    assert session["patch_cols"] * session["patch_rows"] == session["patch_total"]
    assert isinstance(session["minutes_left"], float)

    last = session["last_frame"]
    assert last and "_p1_" in last["file"]
    meta = (service.session.directory or __import__("pathlib").Path(".")) / last["meta"]
    assert meta.exists()
    assert '"patch"' in meta.read_text(encoding="utf-8")

    stopped = service.session_action("stop")["session"]
    assert stopped["active"] is False
    assert stopped["end_reason"] == "arrêt par l'utilisateur"
