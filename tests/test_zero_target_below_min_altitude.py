"""Zero of a target that lies below ``cMinimumAltitude``.

A zero search must not be cut short by the minimum-altitude limit before the trajectory reaches the target: the pure-Python
engines widen the drop and altitude limits for the search (``_zero_search_limits``), and so does bclibc. A shot with a
steep downward look angle puts the target (here 50 m below the muzzle, about 164 ft) under ``cMinimumAltitude=0``. Whatever
the limit, the zero is the same angle, and it agrees with the pure-Python engine (the oracle) to 1e-4 rad.
"""

import warnings

import pytest

from py_ballisticcalc import BaseEngineConfigDict, Calculator
from py_ballisticcalc.drag_model import DragModel
from py_ballisticcalc.drag_tables import TableG7
from py_ballisticcalc.interface import _EngineLoader
from py_ballisticcalc.munition import Ammo, Weapon
from py_ballisticcalc.shot import Shot
from py_ballisticcalc.unit import Angular, Distance, Velocity

pytestmark = [pytest.mark.engine, pytest.mark.slow]


def _shot() -> Shot:
    return Shot(
        weapon=Weapon(sight_height=Distance.Meter(0.1), twist=Distance.Inch(11)),
        ammo=Ammo(DragModel(0.243, TableG7), Velocity.MPS(800.0)),
        look_angle=Angular.Degree(-30.0),
    )


def _zero_rad(engine, min_altitude: float) -> float:
    calc = Calculator(config=BaseEngineConfigDict(cMinimumAltitude=min_altitude), engine=engine)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return calc.set_weapon_zero(_shot(), Distance.Meter(100.0)) >> Angular.Radian


def test_target_below_minimum_altitude_same_zero(loaded_engine_instance):
    at_zero = _zero_rad(loaded_engine_instance, 0.0)
    far_below = _zero_rad(loaded_engine_instance, -60000.0)
    assert at_zero == pytest.approx(far_below, abs=1e-12)


def test_target_below_minimum_altitude_matches_python_oracle(loaded_engine_instance):
    if loaded_engine_instance.__module__.startswith(("py_ballisticcalc.engines", "py_ballisticcalc.")):
        pytest.skip("a pure-Python engine is its own oracle")
    oracle = _EngineLoader.load("python+rk4")
    assert _zero_rad(loaded_engine_instance, 0.0) == pytest.approx(_zero_rad(oracle, 0.0), abs=1e-4)
