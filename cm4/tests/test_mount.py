"""Géométrie de monture et modèle de pointage (lot 6)."""

from __future__ import annotations

import numpy as np
import pytest

from telescope import astronomy
from telescope.config import AxisConfig, MountConfig
from telescope.mount import Measurement, MountGeometry, PointingModel


@pytest.fixture()
def geometry() -> MountGeometry:
    return MountGeometry(MountConfig())


def test_steps_roundtrip(geometry):
    for deg in (-179.5, -90.0, 0.0, 12.3456, 89.9, 179.99):
        steps = geometry.ad_deg_to_steps(deg)
        assert geometry.ad_steps_to_deg(steps) == pytest.approx(deg, abs=1e-3)


def test_default_axis_constants_match_firmware():
    """board.h : STEPS_PER_DEG 1600, butées ±180° AD et ±95° DEC."""
    config = MountConfig()
    assert config.ad.steps_per_deg == 1600
    assert config.ad.min_deg == -180 and config.ad.max_deg == 180
    assert config.dec.min_deg == -95 and config.dec.max_deg == 95
    geometry = MountGeometry(config)
    assert geometry.ad_limits().min_steps == -288000
    assert geometry.ad_limits().max_steps == 288000
    assert geometry.dec_limits().max_steps == 152000


def test_limits_reject_out_of_travel(geometry):
    assert geometry.limits_ok(179.0, 90.0)[0]
    ok, message = geometry.limits_ok(181.0, 0.0)
    assert not ok and "AD" in message
    ok, message = geometry.limits_ok(0.0, 96.0)
    assert not ok and "DEC" in message


def test_slew_duration_matches_trapezoid(geometry):
    # 90° à 800 µpas/s : 144000 pas, accélération 400 µpas/s²
    duration = geometry.slew_duration_s((0, 0), (144000, 0))
    assert duration == pytest.approx(144000 / 800 + 800 / 400, rel=0.05)
    assert geometry.slew_duration_s((0, 0), (0, 0)) == 0.0


def test_model_true_to_mech_inverts():
    truth = PointingModel(np.array([0.18, 0.12, -0.09, -0.13, 0.10, 0.04]), 3, 0.0)
    for ha, dec in ((10.0, 20.0), (-120.0, 55.0), (170.0, -40.0)):
        mech = truth.true_to_mech(ha, dec)
        back_ha, back_dec = truth.mech_to_true(*mech)
        assert astronomy.wrap180(back_ha - ha) == pytest.approx(0.0, abs=1e-3)
        assert back_dec == pytest.approx(dec, abs=1e-3)


def test_identity_model_is_transparent():
    model = PointingModel()
    assert model.true_to_mech(42.0, 13.0) == pytest.approx((42.0, 13.0))


def test_three_star_fit_recovers_injected_error():
    """L'alignement doit retrouver une erreur de mise en station réaliste."""
    truth = PointingModel(np.array([0.2, 0.15, -0.1, -0.12, 0.08, 0.05]), 3, 0.0)
    model = PointingModel()
    stars = [(30.0, 20.0), (-60.0, 45.0), (100.0, -15.0)]
    measurements = [
        Measurement(ha, dec, *truth.true_to_mech(ha, dec)) for ha, dec in stars
    ]
    rms = model.fit(measurements, 3)
    assert rms < 1.0  # résidu en secondes d'arc
    assert model.n_stars == 3

    for ha, dec in ((0.0, 0.0), (-90.0, 60.0), (150.0, -30.0)):
        predicted = model.true_to_mech(ha, dec)
        expected = truth.true_to_mech(ha, dec)
        delta_ha = abs(astronomy.wrap180(predicted[0] - expected[0])) * 3600
        delta_dec = abs(predicted[1] - expected[1]) * 3600
        assert delta_ha < 2.0
        assert delta_dec < 2.0


def test_two_star_fit_only_uses_four_parameters():
    truth = PointingModel(np.array([0.2, 0.0, 0.0, -0.1, 0.0, 0.0]), 2, 0.0)
    model = PointingModel()
    measurements = [
        Measurement(ha, dec, *truth.true_to_mech(ha, dec))
        for ha, dec in ((20.0, 10.0), (-40.0, 40.0))
    ]
    model.fit(measurements, 2)
    assert model.params[2] == 0.0 and model.params[5] == 0.0
    assert model.params[0] == pytest.approx(0.2, abs=1e-6)
    assert model.params[3] == pytest.approx(-0.1, abs=1e-6)


def test_one_star_fit_is_index_only():
    truth = PointingModel(np.array([0.15, 0.0, 0.0, -0.2, 0.0, 0.0]), 1, 0.0)
    model = PointingModel()
    model.fit([Measurement(10.0, 30.0, *truth.true_to_mech(10.0, 30.0))], 1)
    assert model.params[0] == pytest.approx(0.15, abs=1e-6)
    assert model.params[3] == pytest.approx(-0.2, abs=1e-6)
    for index in (1, 2, 4, 5):
        assert model.params[index] == 0.0


def test_fit_requires_measurement():
    with pytest.raises(ValueError):
        PointingModel().fit([], 3)


def test_model_serialisation_roundtrip():
    model = PointingModel(np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6]), 3, 12.0)
    clone = PointingModel.from_dict(model.to_dict())
    assert clone.params == pytest.approx(model.params)
    assert clone.n_stars == 3
    assert clone.rms_arcsec == 12.0
