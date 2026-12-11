"""Parity of the C ABI engine (through the Cython wrapper) with the pure-Python reference.

The core is reachable only through the public engine API. The former assertions that read the core's
internal shot (the per-Mach C_d, the atmosphere density, the stability coefficient) are expressed here
through the records of a trajectory: drag shows up in the velocity sequence, the speed of sound in
``velocity / mach``, the stability coefficient in the spin drift. The tight per-knot C_d and the
density-ratio assertions live in the bclibc C++ tests.
"""

from __future__ import annotations

import math

import pytest

from py_ballisticcalc.drag_model import DragDataPoint, DragModel
from py_ballisticcalc.drag_tables import TableG1, TableG7
from py_ballisticcalc.interface import _EngineLoader
from py_ballisticcalc.munition import Ammo, Weapon
from py_ballisticcalc.shot import Shot, ShotProps
from py_ballisticcalc.trajectory_data import TrajectoryData, TrajFlag
from py_ballisticcalc.unit import Distance, Energy, Velocity, Weight


def _make_shot(twist_in: float = 10.0, table=TableG7) -> Shot:
    # Weight/diameter/length and a non-zero twist so stability, energy and spin drift are non-zero
    dm = DragModel(0.29, table, Weight.Grain(175), Distance.Inch(0.308), Distance.Inch(1.25))
    weapon = Weapon(twist=Distance.Inch(twist_in))
    return Shot(ammo=Ammo(dm=dm, mv=Velocity.FPS(2780)), weapon=weapon)


@pytest.fixture(scope="module")
def cy():
    return _EngineLoader.load("cython+rk4")({})


@pytest.fixture(scope="module")
def py():
    return _EngineLoader.load("python+rk4")({})


@pytest.mark.parametrize(
    "table",
    [TableG7, TableG1, [DragDataPoint(0.5, 0.2), DragDataPoint(1.5, 0.18)]],
    ids=["G7", "G1", "MIN2"],
)
def test_drag_curve_trajectory_parity(cy, py, table):
    """Drag errors show up in the velocity; the 2-point table exercises the shortest spline path."""
    shot = _make_shot(table=table)
    a = cy.integrate(shot, Distance.Yard(500), Distance.Yard(100), filter_flags=TrajFlag.RANGE)
    b = py.integrate(shot, Distance.Yard(500), Distance.Yard(100), filter_flags=TrajFlag.RANGE)
    assert len(a) == len(b) >= 5
    for x, y in zip(a, b):
        vx, vy = x.velocity >> Velocity.FPS, y.velocity >> Velocity.FPS
        assert math.isclose(vx, vy, rel_tol=1e-9, abs_tol=1e-9)
        assert math.isclose(x.height >> Distance.Foot, y.height >> Distance.Foot, rel_tol=1e-6, abs_tol=1e-6)


def test_speed_of_sound_parity(cy):
    """velocity / mach of a record is the speed of sound at its altitude (standard atmosphere: constant here)."""
    shot = _make_shot()
    rows = cy.integrate(shot, Distance.Yard(600), Distance.Yard(100), filter_flags=TrajFlag.RANGE)
    for r in rows:
        alt = (shot.atmo.altitude >> Distance.Foot) + (r.height >> Distance.Foot)
        _, py_mach_fps = shot.atmo.get_density_and_mach_for_altitude(alt)
        c_mach_fps = (r.velocity >> Velocity.FPS) / r.mach
        assert c_mach_fps > 0
        assert math.isclose(c_mach_fps, py_mach_fps, rel_tol=1e-6, abs_tol=1e-6)


def test_spin_drift_parity(cy):
    """Windage difference between the twisted and the untwisted shot at time t is ShotProps.spin_drift(t)."""
    shot = _make_shot(10.0)
    flat = _make_shot(0.0)
    sp = ShotProps.from_shot(shot)
    assert sp.stability_coefficient > 0
    a = cy.integrate(shot, Distance.Yard(300), Distance.Yard(300), 0.01, TrajFlag.RANGE)
    b = cy.integrate(flat, Distance.Yard(300), Distance.Yard(300), 0.01, TrajFlag.RANGE)
    assert len(a) == len(b) > 10
    prev = 0.0
    checked = 0
    for ra, rb in zip(a, b):
        if ra.time > 0.5:
            break
        diff = (ra.windage >> Distance.Foot) - (rb.windage >> Distance.Foot)
        expected = sp.spin_drift(ra.time)
        assert math.isclose(diff, expected, rel_tol=1e-9, abs_tol=1e-12)
        assert diff >= prev - 1e-12
        prev = diff
        checked += 1
    assert checked > 10


def test_energy_and_ogw_parity(cy):
    shot = _make_shot()
    sp = ShotProps.from_shot(shot)
    rows = cy.integrate(shot, Distance.Yard(500), Distance.Yard(100), filter_flags=TrajFlag.RANGE)
    for r in rows:
        v = r.velocity >> Velocity.FPS
        assert math.isclose(r.energy >> Energy.FootPound, TrajectoryData.calculate_energy(sp.weight_grains, v),
                            rel_tol=1e-11, abs_tol=1e-11)
        # The pound unit constant (0.000142857143) limits the round trip through a Weight to about 1e-9
        assert math.isclose(r.ogw >> Weight.Pound, TrajectoryData.calculate_ogw(sp.weight_grains, v),
                            rel_tol=1e-8, abs_tol=1e-8)
