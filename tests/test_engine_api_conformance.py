"""Every engine has the same API: the eight methods of ``EngineProtocol``.

``EngineProtocol`` (``py_ballisticcalc.generics.engine``) requires ``integrate``, ``zero_angle``, ``zero_point``,
``find_zero_angle``, ``find_zero_point``, ``find_apex``, ``find_max_range`` and ``integrate_raw_at``.  Every in-tree engine
has all of them: the cythonized engines natively, the Python and SciPy engines through ``BaseIntegrationEngine`` /
``SciPyIntegrationEngine``, and the tiny ctypes engines by inheriting ``BaseIntegrationEngine`` (their ``integrate_raw_at``
inherits too but raises ``NotImplementedError``: the driver has no ``filter_factory`` hook, so the behaviour tests of
``integrate_raw_at`` skip it).  The tests below pin the presence and the signatures of the methods, and the error contract
of ``find_apex`` and ``find_max_range`` that is common to all engines.

Run per engine, e.g. ``pytest tests/test_engine_api_conformance.py --engine=python+rk4``.
"""

import inspect
import warnings

import pytest

from py_ballisticcalc import Calculator, DragModel, Shot, TableG7, Weapon
from py_ballisticcalc.exceptions import SolverRuntimeError
from py_ballisticcalc.generics.engine import EngineProtocol
from py_ballisticcalc.munition import Ammo
from py_ballisticcalc.unit import Angular, Distance, Velocity

pytestmark = pytest.mark.engine

#: Leading parameter names, as the cythonized engines (``base_engine.pyi``) and the protocol spell them.
REQUIRED = {
    "integrate": ("shot_info", "max_range", "dist_step", "time_step", "filter_flags", "dense_output"),
    "zero_angle": ("shot_info", "distance"),
    "zero_point": ("shot_info", "distance"),
    "find_zero_angle": ("shot_info", "distance", "lofted"),
    "find_zero_point": ("shot_info", "distance", "lofted"),
    "find_apex": ("shot_info",),
    "find_max_range": ("shot_info", "angle_bracket_deg"),
    "integrate_raw_at": ("shot_info", "key_attribute", "target_value"),
}


def _parameters(method, name: str) -> tuple[str, ...]:
    try:
        signature = inspect.signature(method)
    except ValueError:  # a compiled method without an embedded signature (the cythonized engines)
        pytest.skip(f"{name}: no introspectable signature (compiled method)")
    return tuple(p for p in signature.parameters)


def test_engine_is_an_engine_protocol(loaded_engine_instance):
    """The runtime-checkable protocol (the eight required methods)."""
    assert isinstance(loaded_engine_instance({}), EngineProtocol)


@pytest.mark.parametrize("name", list(REQUIRED))
def test_engine_has_the_method(loaded_engine_instance, name):
    assert callable(getattr(loaded_engine_instance({}), name, None)), (
        f"{loaded_engine_instance.__name__}.{name} is missing"
    )


@pytest.mark.parametrize("name", list(REQUIRED))
def test_engine_method_signature_is_compatible(loaded_engine_instance, name):
    """The shared leading parameters have the names of the cythonized engines (callers may pass them by keyword)."""
    expected = REQUIRED[name]
    parameters = _parameters(getattr(loaded_engine_instance({}), name), name)
    assert parameters[: len(expected)] == expected, f"{name}{parameters} does not start with {expected}"


def _shot(
    relative_angle_deg: float | None = None, look_angle_deg: float | None = None, cant_angle_deg: float | None = None
) -> Shot:
    shot = Shot(
        weapon=Weapon(sight_height=Distance.Meter(0.1), twist=Distance.Inch(11)),
        ammo=Ammo(DragModel(0.243, TableG7), Velocity.MPS(800.0)),
    )
    if look_angle_deg is not None:
        shot.look_angle = Angular.Degree(look_angle_deg)
    if cant_angle_deg is not None:
        shot.cant_angle = Angular.Degree(cant_angle_deg)
    if relative_angle_deg is not None:
        shot.relative_angle = Angular.Degree(relative_angle_deg)
    return shot


def test_find_apex_returns_the_apex(loaded_engine_instance):
    """``find_apex`` of a lofted shot: a positive time and height, and the point is above the muzzle."""
    apex = Calculator(engine=loaded_engine_instance).find_apex(_shot(3.0))
    assert apex.time > 0
    assert (apex.height >> Distance.Foot) > 0
    assert (apex.distance >> Distance.Foot) > 0


@pytest.mark.parametrize("elevation_deg", [0.0, -1.0], ids=["flat", "downward"])
def test_find_apex_needs_a_positive_barrel_elevation(loaded_engine_instance, elevation_deg):
    """The documented contract: ``ValueError`` if the barrel elevation is not greater than 0 (same on every engine)."""
    with pytest.raises(ValueError, match="elevation"):
        Calculator(engine=loaded_engine_instance).find_apex(_shot(elevation_deg))


@pytest.mark.parametrize("bracket", [(0.0, 0.0), (-5.0, -1.0)], ids=["degenerate", "below_horizon"])
def test_find_max_range_without_a_crossing_does_not_raise(loaded_engine_instance, bracket):
    """A bracket with no launch angle that comes back down through the line of sight returns 0 ft, never raises."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # one "No ZERO_DOWN found" warning per probe
        max_range, _ = Calculator(engine=loaded_engine_instance).find_max_range(_shot(), bracket)
    assert max_range >> Distance.Foot == 0.0


def test_find_max_range_of_a_reversed_bracket_is_the_range_at_its_middle(loaded_engine_instance):
    """A reversed bracket (30, 10) is not searched: the answer is the range of the launch angle in the middle, 20 degrees.

    The same on every engine (the SciPy engine used to return 0 ft).  The value is that of the cythonized engines for
    ``_shot()`` (13685.77 ft); the SciPy engines integrate with their own tolerance, so it is compared at 1e-3.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        max_range, angle = Calculator(engine=loaded_engine_instance).find_max_range(_shot(), (30.0, 10.0))
    assert max_range >> Distance.Foot == pytest.approx(13685.77, rel=1e-3)
    assert angle >> Angular.Degree == pytest.approx(20.0, abs=1e-6)


@pytest.mark.parametrize(
    "bracket",
    [
        (float("nan"), 90.0),
        (0.0, float("nan")),
        (float("nan"), float("nan")),
        (0.0, float("inf")),
        (float("-inf"), 90.0),
        (float("-inf"), float("inf")),
        (float("inf"), float("inf")),
        (float("-inf"), float("-inf")),
        (float("inf"), 0.0),
        (0.0, float("-inf")),
    ],
    ids=[
        "nan_low",
        "nan_high",
        "nan_both",
        "inf_high",
        "inf_low",
        "inf_both",
        "inf_inf",
        "ninf_ninf",
        "inf_low_0",
        "ninf_high",
    ],
)
def test_find_max_range_with_a_non_finite_bracket_raises(loaded_engine_instance, bracket):
    """A NaN or infinite bound raises ``SolverRuntimeError`` on every engine (a level shot without a cant)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(SolverRuntimeError):
            Calculator(engine=loaded_engine_instance).find_max_range(_shot(), bracket)


@pytest.mark.parametrize(
    "bracket",
    [
        (float("nan"), 90.0),
        (0.0, float("nan")),
        (0.0, float("inf")),
        (float("-inf"), 90.0),
        (float("nan"), float("nan")),
    ],
    ids=["nan_low", "nan_high", "inf_high", "inf_low", "nan_both"],
)
@pytest.mark.parametrize(
    "look_deg, cant_deg",
    [(0.0, 30.0), (-10.0, 0.0), (-10.0, 30.0), (10.0, 30.0)],
    ids=["level_cant", "downhill", "downhill_cant", "uphill_cant"],
)
def test_find_max_range_with_a_non_finite_bracket_raises_at_every_look_angle_and_cant(
    loaded_engine_instance, bracket, look_deg, cant_deg
):
    """A NaN or infinite bound raises ``SolverRuntimeError`` for a downhill line of sight and with a cant too.

    The cythonized engines used to return 0 ft for a downhill look angle and, with a cant, to clamp the bound to the
    reachable elevations (swallowing a NaN); bclibc f7684c3 rejects the bound before the search, as the Python engines do.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(SolverRuntimeError):
            Calculator(engine=loaded_engine_instance).find_max_range(_shot(None, look_deg, cant_deg), bracket)


@pytest.mark.parametrize("bracket", [(0.0, 0.0), (-5.0, -1.0)], ids=["degenerate", "below_horizon"])
def test_find_max_range_without_a_crossing_does_not_raise_with_a_cant(loaded_engine_instance, bracket):
    """The finite brackets without a crossing still return 0 ft (no raise) with a cant."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        max_range, _ = Calculator(engine=loaded_engine_instance).find_max_range(_shot(None, 0.0, 30.0), bracket)
    assert max_range >> Distance.Foot == 0.0
