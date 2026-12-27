#!/usr/bin/env python3
"""Generate (or check) the bclibc convergence fixture from the pure-Python engines of py_ballisticcalc.

The fixture is a language-neutral JSON file: a set of shots (inputs in explicit raw units) and a set of cases (shot x
integration method x operation) with the numbers the Python spec produces and the tolerance each wrapper of bclibc
must meet.  The oracle is ALWAYS the pure-Python engines (``py_ballisticcalc.engines``: euler, rk4, verlet); never the
ctypes or Cython wrappers, which are what the fixture checks.  The data lives in bclibc (``tests/convergence/``), this
generator in the Python repository, and every wrapper has one consumer test that reads the data.  The schema, the units and
the tolerance policy are documented in ``tests/convergence/README.md`` of bclibc.

Usage::

    python3 -I tools/gen_convergence.py --out <dir>      # writes <dir>/convergence.json
    python3 -I tools/gen_convergence.py --check <dir>    # regenerates in memory and compares with <dir>/convergence.json
    python3 -I tools/gen_convergence.py --suggest        # prints sighting-in elevations for the shot catalog (dev aid)

``-I`` (isolated mode) keeps the working directory and PYTHONPATH out of ``sys.path``; py_ballisticcalc must be installed
(``pip install -e .`` is enough).  Coriolis is not part of the fixture (latitude/azimuth are never set): the core and
the Python spec differ there on purpose (C13b).

The output is deterministic: no timestamps (the date is the commit date of the checked-out Python repository), stable key
order, floats written with ``repr`` (shortest round-trip form).  ``--check`` compares everything but the ``meta``
provenance keys (git shas, date, python version), byte for byte, or within ``--rtol`` for a platform with a different libm.
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import math
import platform
import subprocess
import sys
import time
import warnings
from pathlib import Path
from typing import Any

warnings.simplefilter("ignore")

from py_ballisticcalc import (
    Ammo,
    Atmo,
    DragModel,
    EulerIntegrationEngine,
    RK4IntegrationEngine,
    Shot,
    TableG1,
    TableG7,
    VelocityVerletIntegrationEngine,
    Weapon,
    Wind,
)
from py_ballisticcalc.drag_model import DragDataPoint
from py_ballisticcalc.unit import (
    Angular,
    Distance,
    Energy,
    Pressure,
    Temperature,
    Velocity,
    Weight,
)

logging.getLogger("py_balcalc").setLevel(logging.ERROR)  # the zero search logs every probe that misses the range
warnings.simplefilter("ignore")  # the library re-enables some warnings on import
SCHEMA_VERSION = 1
GENERATOR_VERSION = 1
FIXTURE_NAME = "convergence.json"

# ---------------------------------------------------------------------------------------------------------------------
# Methods and oracles
# ---------------------------------------------------------------------------------------------------------------------

#: The fixed-step methods have a pure-Python engine: their oracle is that engine itself, with the default step.
FIXED_ENGINES = {
    "euler": EulerIntegrationEngine,
    "rk4": RK4IntegrationEngine,
    "verlet": VelocityVerletIntegrationEngine,
}
#: The adaptive methods (Cash-Karp, Dormand-Prince, Tsitouras) are bclibc-only: the spec has no pure-Python engine for
#: them.  Their oracle is the pure-Python RK4 with the step cut to this fraction (converged to ~2e-5 relative, see README).
ADAPTIVE_METHODS = ("rkck", "dopri", "tsitouras")
ADAPTIVE_REFERENCE_STEP = 0.25
METHODS = ("euler", "rk4", "verlet", "rkck", "dopri", "tsitouras")
#: narrowed by --methods (dev aid: a quick check that the catalog is answerable); the committed fixture has all six
ACTIVE_METHODS = METHODS

# ---------------------------------------------------------------------------------------------------------------------
# Tolerances.  A value passes when |actual - expected| <= abs + rel * |expected|.  Justification: README.md and `policy`.
# Measured spread (see the README): fixed-step methods agree with the oracle to <1e-9 relative; the adaptive methods are
# at their default tolerance (1e-6) and differ from the converged reference by up to ~2e-4 relative.
# ---------------------------------------------------------------------------------------------------------------------

#: which tolerance kind each expected field belongs to
FIELD_KINDS = {
    "time": "time",
    "distance": "length",
    "height": "length",
    "slant_height": "length",
    "windage": "length",
    "slant_distance": "length",
    "drop_angle": "angle",
    "windage_angle": "angle",
    "angle": "angle",
    "velocity": "velocity",
    "mach": "mach",
    "energy": "energy",
    "density_ratio": "ratio",
    "drag": "ratio",
    "zero_angle": "zero_angle",
    "max_range": "max_range",
    "max_range_angle": "max_range_angle",
    "raw_time": "time",
    "raw_position": "length",
    "raw_velocity": "velocity",
    "raw_mach": "velocity",
}

TOLERANCES = {
    "fixed": {
        "time": {"abs": 1e-9, "rel": 1e-7},
        "length": {"abs": 1e-7, "rel": 1e-7},
        "angle": {"abs": 1e-9, "rel": 1e-7},
        "velocity": {"abs": 1e-6, "rel": 1e-7},
        "mach": {"abs": 1e-9, "rel": 1e-7},
        "energy": {"abs": 1e-5, "rel": 1e-7},
        "ratio": {"abs": 1e-9, "rel": 1e-7},
        "zero_angle": {"abs": 1e-8, "rel": 0.0},
        "max_range": {"abs": 1.0, "rel": 1e-5},
        "max_range_angle": {"abs": 1e-3, "rel": 0.0},
    },
    "adaptive": {
        "time": {"abs": 1e-6, "rel": 1e-3},
        "length": {"abs": 5e-3, "rel": 1e-3},
        "angle": {"abs": 1e-6, "rel": 1e-3},
        "velocity": {"abs": 1e-2, "rel": 1e-3},
        "mach": {"abs": 1e-6, "rel": 1e-3},
        "energy": {"abs": 1e-2, "rel": 2e-3},
        "ratio": {"abs": 1e-6, "rel": 1e-3},
        "zero_angle": {"abs": 5e-5, "rel": 0.0},
        "max_range": {"abs": 5.0, "rel": 1e-3},
        "max_range_angle": {"abs": 5e-3, "rel": 0.0},
    },
}
POLICY = {
    "check": "|actual - expected| <= abs + rel * |expected|, per field; the field -> kind map is `field_kinds`",
    "fixed": (
        "euler, rk4, verlet: the same algorithm and the same step as the pure-Python engine of that name, in double "
        "precision; only libm differences (exp/pow/sin/cos) and the rounding of the iterative zero search may differ. "
        "Observed spread against the oracle is below 1e-9 relative; the tolerance leaves 100x for another libm or "
        "architecture. zero_angle is the angle the search stopped at (accuracy 5e-6 ft slant error at the target); "
        "max_range / max_range_angle come from a golden-section search whose tolerance is looser, the range is flat near the optimum."
    ),
    "adaptive": (
        "rkck, dopri, tsitouras: no pure-Python engine exists, so the oracle is RK4 with the step cut to "
        "ADAPTIVE_REFERENCE_STEP (converged to ~2e-5 relative). The adaptive engines run at their default tolerances "
        "(rtol = atol = 1e-6) and their step control is their own, so they differ from the reference by up to ~3e-4 "
        "relative (largest in time and energy). The tolerance is a plausibility envelope against "
        "gross errors (units, drag, wind, atmosphere, gravity, geometry), not a convergence proof. The absolute floors "
        "(5e-3 ft in lengths, 1e-2 fps in velocities) are for the crosswind components, which are near zero where a wind "
        "segment ends: a wind step is a discontinuity of the ODE, every RK method loses order across it and the "
        "difference to the reference is about 1-3 mm (observed 2.8e-3 ft, 3.7e-3 fps)."
    ),
}

# ---------------------------------------------------------------------------------------------------------------------
# Shot catalog.  Inputs are in explicit raw units (see README): the key suffix is the unit.
# ---------------------------------------------------------------------------------------------------------------------

RANGE, ALL = 8, 31  # TrajFlag.RANGE, TrajFlag.ALL (ZERO_UP 1, ZERO_DOWN 2, MACH 4, RANGE 8, APEX 16)


def _atmo(altitude_m=0.0, pressure_hpa=1013.25, temperature_c=15.0, humidity_pct=0.0, powder_temp_c=None):
    return {
        "altitude_m": altitude_m,
        "pressure_hpa": pressure_hpa,
        "temperature_c": temperature_c,
        "humidity_pct": humidity_pct,
        "powder_temp_c": temperature_c if powder_temp_c is None else powder_temp_c,
    }


def _wind(speed_mps, direction_from_deg, until_m=None):
    return {"speed_mps": speed_mps, "direction_from_deg": direction_from_deg, "until_m": until_m}


def _shot(
    sid,
    description,
    *,
    drag="G7",
    bc,
    weight_gr,
    diameter_in,
    length_in,
    mv_mps,
    sight_height_in,
    twist_in,
    elevation_deg,
    atmo=None,
    winds=(),
    look_deg=0.0,
    relative_deg=0.0,
    cant_deg=0.0,
    table=None,
    powder=None,
    config=None,
    ops,
):
    spec = {
        "id": sid,
        "description": description,
        "bullet": {
            "drag_model": drag,
            "drag_table": table,
            "bc": bc,
            "weight_gr": float(weight_gr),
            "diameter_in": diameter_in,
            "length_in": length_in,
        },
        "muzzle_velocity_mps": float(mv_mps),
        "powder": powder or {"use_sensitivity": False, "temp_modifier_per_15c": 0.0},
        "weapon": {
            "sight_height_in": sight_height_in,
            "twist_in": float(twist_in),
            "zero_elevation_deg": elevation_deg,
        },
        "atmo": atmo or _atmo(),
        "winds": list(winds),
        "look_angle_deg": float(look_deg),
        "relative_angle_deg": float(relative_deg),
        "cant_deg": float(cant_deg),
        "config": config or {},
    }
    return spec, ops


def _ints(name, max_range_m, step_m, flags=RANGE, time_step_s=0.0):
    return {
        "name": name,
        "max_range_m": float(max_range_m),
        "step_m": float(step_m),
        "time_step_s": time_step_s,
        "flags": flags,
    }


# raw_at keys: time [s], position.x/position.y [ft], velocity.y [fps]
def _raw(key, value):
    return {"key": key, "value": float(value)}


CATALOG = [
    _shot(
        "rifle308_g7",
        ".308 Win 175gr G7 BC 0.25, 800 m/s, 2 in sight, standard atmosphere, no wind, sighted in at 100 m",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        ops={
            "integrate": [
                _ints("range", 1000, 100),
                _ints("all_flags", 1000, 250, ALL),
                _ints("time_rows", 600, 100, RANGE, 0.25),
            ],
            "apex": True,
            "max_range": True,
            "zero": [100, 800],
            "raw_at": [_raw("time", 0.5), _raw("position.x", 1640.42)],
        },
    ),
    _shot(
        "rifle223_g1_short",
        ".223 55gr G1 BC 0.243, 990 m/s, light 45 deg crosswind, short range",
        drag="G1",
        bc=0.243,
        weight_gr=55,
        diameter_in=0.224,
        length_in=0.75,
        mv_mps=990,
        sight_height_in=1.5,
        twist_in=9,
        elevation_deg=0.0,
        winds=[_wind(3.0, 45.0)],
        ops={
            "integrate": [_ints("range", 400, 50), _ints("all_flags", 400, 100, ALL)],
            "apex": True,
            "zero": [100, 200],
            "raw_at": [_raw("position.x", 984.25)],
        },
    ),
    _shot(
        "rifle338_long_2500",
        ".338 Lapua 300gr G7 BC 0.38, 790 m/s, 2500 m: long range, transonic and subsonic",
        bc=0.38,
        weight_gr=300,
        diameter_in=0.338,
        length_in=1.7,
        mv_mps=790,
        sight_height_in=2.2,
        twist_in=10,
        elevation_deg=0.0,
        winds=[_wind(2.0, 90.0)],
        ops={
            "integrate": [_ints("range", 2500, 250), _ints("all_flags", 2500, 500, ALL)],
            "apex": True,
            "max_range": True,
            "zero": [100, 1800],
            "raw_at": [_raw("position.x", 4921.26), _raw("velocity.y", -100.0)],
        },
    ),
    _shot(
        "uphill_30",
        ".308 as rifle308_g7, look angle +30 deg, slant range 700 m",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        look_deg=30.0,
        ops={
            "integrate": [_ints("range", 700, 100), _ints("all_flags", 700, 250, ALL)],
            "apex": True,
            "max_range": True,
            "zero": [300, 600],
            "raw_at": [_raw("position.x", 1500.0)],
        },
    ),
    _shot(
        "downhill_30",
        ".308 as rifle308_g7, look angle -30 deg, slant range 700 m",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        look_deg=-30.0,
        ops={
            "integrate": [_ints("range", 700, 100), _ints("all_flags", 700, 250, ALL)],
            "max_range": True,
            "zero": [300, 600],
            "raw_at": [_raw("position.x", 1500.0)],
        },
    ),
    _shot(
        "steep_up_60",
        ".308 as rifle308_g7, look angle +60 deg, slant range 500 m",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        look_deg=60.0,
        ops={
            "integrate": [_ints("range", 500, 100), _ints("all_flags", 500, 100, ALL, 0.0)],
            "apex": True,
            "max_range": True,
            "zero": [300, 500],
            "raw_at": [_raw("time", 0.3)],
        },
    ),
    _shot(
        "steep_down_45",
        ".308 as rifle308_g7, look angle -45 deg, slant range 600 m",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        look_deg=-45.0,
        ops={
            "integrate": [_ints("range", 600, 100)],
            "zero": [200, 500],
            "raw_at": [_raw("time", 0.4)],
        },
    ),
    _shot(
        "strong_crosswind",
        ".308 as rifle308_g7 in a 15 m/s full crosswind (from the left)",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        winds=[_wind(15.0, 90.0)],
        ops={
            "integrate": [_ints("range", 800, 100), _ints("all_flags", 800, 200, ALL)],
            "zero": [300, 600],
            "raw_at": [_raw("position.x", 1968.5)],
        },
    ),
    _shot(
        "multi_wind",
        ".308 as rifle308_g7 with three wind segments (90 deg to 300 m, 270 deg to 600 m, 45 deg after)",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        winds=[_wind(4.0, 90.0, 300.0), _wind(8.0, 270.0, 600.0), _wind(6.0, 45.0, None)],
        ops={
            "integrate": [_ints("range", 900, 100)],
            "zero": [500],
            "raw_at": [_raw("position.x", 2625.0)],
        },
    ),
    _shot(
        "high_altitude_cold",
        ".308 at 3000 m altitude, 701 hPa, -10 C, 30 % humidity",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        atmo=_atmo(3000.0, 701.0, -10.0, 30.0),
        ops={
            "integrate": [_ints("range", 1000, 100), _ints("all_flags", 1000, 250, ALL)],
            "zero": [300, 800],
            "raw_at": [_raw("position.x", 3000.0)],
        },
    ),
    _shot(
        "hot_humid_sea",
        ".308 at sea level, 38 C, 85 % humidity, 1005 hPa",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        atmo=_atmo(0.0, 1005.0, 38.0, 85.0),
        ops={
            "integrate": [_ints("range", 1000, 100)],
            "zero": [300],
            "raw_at": [_raw("time", 1.0)],
        },
    ),
    _shot(
        "vacuum_45",
        "vacuum (pressure 0): 12.7 mm bullet, 150 m/s, 45 deg: a parabola with an analytic apex (574 m) and maximum range (2294 m)",
        bc=1.05,
        drag="G1",
        weight_gr=750,
        diameter_in=0.51,
        length_in=2.3,
        mv_mps=150,
        sight_height_in=0.0,
        twist_in=15,
        elevation_deg=45.0,
        atmo=_atmo(0.0, 0.0, 15.0, 0.0),
        ops={
            "integrate": [_ints("range", 2500, 500), _ints("time_rows", 2500, 500, RANGE, 2.0)],
            "apex": True,
            "max_range": True,
            "zero": [1500],
            "lofted": [1500],
            "raw_at": [_raw("time", 10.0), _raw("velocity.y", 0.0)],
        },
    ),
    _shot(
        "thin_air_8km",
        ".308 fired at 20 deg at 8000 m altitude (356 hPa, -37 C): high flight, thin air, Mach changes along the way",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=20.0,
        atmo=_atmo(8000.0, 356.0, -37.0, 0.0),
        ops={
            "integrate": [_ints("range", 6000, 1000), _ints("all_flags", 6000, 2000, ALL)],
            "apex": True,
            "max_range": True,
            "raw_at": [_raw("time", 10.0)],
        },
    ),
    _shot(
        "cant_10",
        ".308 as rifle308_g7 with a 10 deg cant and a 2.5 in sight",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.5,
        twist_in=11,
        elevation_deg=0.0,
        cant_deg=10.0,
        ops={
            "integrate": [_ints("range", 800, 100), _ints("all_flags", 800, 250, ALL)],
            "apex": True,
            "zero": [100, 500],
            "raw_at": [_raw("position.x", 1640.42)],
        },
    ),
    _shot(
        "cant_30_uphill_hold",
        ".308 with a 30 deg cant, a 3 in sight, look +15 deg and a 0.3 deg hold on top of the zero elevation",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=3.0,
        twist_in=11,
        elevation_deg=0.0,
        cant_deg=30.0,
        look_deg=15.0,
        relative_deg=0.3,
        ops={
            "integrate": [_ints("range", 700, 100)],
            "apex": True,
            "zero": [100, 400],
            "raw_at": [_raw("position.x", 1000.0)],
        },
    ),
    _shot(
        "pistol_subsonic",
        "9 mm 124gr G1 BC 0.15 at 360 m/s: subsonic, high drag, short range",
        drag="G1",
        bc=0.15,
        weight_gr=124,
        diameter_in=0.355,
        length_in=0.6,
        mv_mps=360,
        sight_height_in=0.8,
        twist_in=10,
        elevation_deg=0.0,
        ops={
            "integrate": [_ints("range", 200, 25), _ints("time_rows", 200, 50, RANGE, 0.1)],
            "apex": True,
            "max_range": True,
            "zero": [25, 50],
            "raw_at": [_raw("position.x", 328.084)],
        },
    ),
    _shot(
        "transonic_223_1200",
        ".223 77gr G7 BC 0.19, 800 m/s: crosses Mach 1 inside 1200 m (MACH event row)",
        bc=0.19,
        weight_gr=77,
        diameter_in=0.224,
        length_in=0.99,
        mv_mps=800,
        sight_height_in=1.9,
        twist_in=8,
        elevation_deg=0.0,
        atmo=_atmo(500.0, 955.0, 20.0, 40.0),
        ops={
            "integrate": [_ints("range", 1200, 100), _ints("all_flags", 1200, 300, ALL)],
            "zero": [100, 700],
            "raw_at": [_raw("position.x", 3280.84), _raw("time", 1.5)],
        },
    ),
    _shot(
        "bmg_lofted_40",
        ".50 BMG 750gr G1 BC 1.05 at 880 m/s fired at 40 deg: long flight, apex, maximum range, lofted zero",
        drag="G1",
        bc=1.05,
        weight_gr=750,
        diameter_in=0.51,
        length_in=2.3,
        mv_mps=880,
        sight_height_in=3.0,
        twist_in=15,
        elevation_deg=40.0,
        ops={
            "integrate": [_ints("range", 6000, 1000), _ints("all_flags", 6000, 2000, ALL)],
            "apex": True,
            "max_range": True,
            "zero": [2000],
            "lofted": [3000],
            "raw_at": [_raw("time", 15.0), _raw("velocity.y", 0.0)],
        },
    ),
    _shot(
        "spin_left_twist",
        ".308 as rifle308_g7 with a left-hand 12 in twist: spin drift to the left, 1000 m",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=-12,
        elevation_deg=0.0,
        ops={
            "integrate": [_ints("range", 1000, 200)],
            "zero": [500],
            "raw_at": [_raw("position.x", 3280.84)],
        },
    ),
    _shot(
        "powder_sensitive_cold",
        ".308 with powder sensitivity: 15 C baseline velocity, powder at 0 C, 1.2 % (0.012) per 15 C",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        atmo=_atmo(0.0, 1013.25, 0.0, 0.0, powder_temp_c=0.0),
        powder={"use_sensitivity": True, "baseline_powder_temp_c": 15.0, "temp_modifier_per_15c": 0.012},
        ops={
            "integrate": [_ints("range", 800, 200)],
            "zero": [300],
            "raw_at": [_raw("time", 0.4)],
        },
    ),
    _shot(
        "custom_drag_table",
        "custom (Mach, Cd) drag table instead of a standard G1/G7, BC 1.0",
        drag="custom",
        bc=1.0,
        weight_gr=150,
        diameter_in=0.308,
        length_in=1.1,
        mv_mps=850,
        sight_height_in=2.0,
        twist_in=11,
        table=[[0.0, 0.2], [0.7, 0.2], [0.95, 0.28], [1.05, 0.42], [1.3, 0.38], [2.0, 0.3], [3.0, 0.25], [5.0, 0.2]],
        elevation_deg=0.0,
        ops={
            "integrate": [_ints("range", 800, 100), _ints("all_flags", 800, 200, ALL)],
            "zero": [300],
            "raw_at": [_raw("position.x", 1640.42)],
        },
    ),
    _shot(
        "low_gravity",
        ".308 as rifle308_g7 under a gravity of 12.17 ft/s^2 (config override cGravityConstant)",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        config={"cGravityConstant": -12.17},
        ops={
            "integrate": [_ints("range", 1000, 200)],
            "apex": True,
            "zero": [300],
            "raw_at": [_raw("time", 0.6)],
        },
    ),
    _shot(
        "min_velocity_stop",
        ".308 as rifle308_g7 with cMinimumVelocity 1200 fps: the integration stops early, before the requested range",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.0,
        twist_in=11,
        elevation_deg=0.0,
        config={"cMinimumVelocity": 1200.0},
        ops={
            "integrate": [_ints("range", 1500, 100)],
            "zero": [300],
        },
    ),
    _shot(
        "close_range_10m",
        "short range: sight height 2.5 in, zero at 10 m, rows to 25 m (the geometric close-target path of the zero search)",
        bc=0.25,
        weight_gr=175,
        diameter_in=0.308,
        length_in=1.24,
        mv_mps=800,
        sight_height_in=2.5,
        twist_in=11,
        elevation_deg=0.0,
        ops={
            "integrate": [_ints("range", 25, 5)],
            "zero": [10, 25],
            "raw_at": [_raw("position.x", 49.2126)],
        },
    ),
]

# ---------------------------------------------------------------------------------------------------------------------
# Elevations (raw inputs): sighting-in angle of each shot, in degrees, rounded to 3 decimals; see `--suggest`.
# ---------------------------------------------------------------------------------------------------------------------

#: id -> weapon zero_elevation_deg (pitch above the line of sight), the RK4 sighting-in at the shot's first zero distance, rounded
#: to 3 decimals (``--suggest``).  The shots that fire at a fixed angle (vacuum_45, thin_air_8km, bmg_lofted_40) keep the catalog value.
ELEVATIONS: dict[str, float] = {
    "rifle308_g7": 0.075,
    "rifle223_g1_short": 0.054,
    "rifle338_long_2500": 0.079,
    "uphill_30": 0.143,
    "downhill_30": 0.142,
    "steep_up_60": 0.082,
    "steep_down_45": 0.079,
    "strong_crosswind": 0.165,
    "multi_wind": 0.297,
    "high_altitude_cold": 0.158,
    "hot_humid_sea": 0.162,
    "cant_10": 0.082,
    "cant_30_uphill_hold": 0.081,
    "pistol_subsonic": 0.103,
    "transonic_223_1200": 0.074,
    "spin_left_twist": 0.297,
    "powder_sensitive_cold": 0.170,
    "custom_drag_table": 0.131,
    "low_gravity": 0.068,
    "min_velocity_stop": 0.165,
    "close_range_10m": 0.368,
}


# ---------------------------------------------------------------------------------------------------------------------
# Building Python objects from the JSON-able specs
# ---------------------------------------------------------------------------------------------------------------------


def build_shot(spec: dict[str, Any]) -> Shot:
    b = spec["bullet"]
    if b["drag_model"] == "G1":
        table = TableG1
    elif b["drag_model"] == "G7":
        table = TableG7
    elif b["drag_model"] == "custom":
        table = [DragDataPoint(m, cd) for m, cd in b["drag_table"]]
    else:
        raise ValueError(b["drag_model"])
    dm = DragModel(
        b["bc"],
        table,
        weight=Weight.Grain(b["weight_gr"]),
        diameter=Distance.Inch(b["diameter_in"]),
        length=Distance.Inch(b["length_in"]),
    )
    p = spec["powder"]
    if p["use_sensitivity"]:
        ammo = Ammo(
            dm,
            mv=Velocity.MPS(spec["muzzle_velocity_mps"]),
            powder_temp=Temperature.Celsius(p["baseline_powder_temp_c"]),
            temp_modifier=p["temp_modifier_per_15c"],
            use_powder_sensitivity=True,
        )
    else:
        ammo = Ammo(dm, mv=Velocity.MPS(spec["muzzle_velocity_mps"]))
    w = spec["weapon"]
    weapon = Weapon(
        sight_height=Distance.Inch(w["sight_height_in"]),
        twist=Distance.Inch(w["twist_in"]),
        zero_elevation=Angular.Degree(w["zero_elevation_deg"]),
    )
    a = spec["atmo"]
    atmo = Atmo(
        altitude=Distance.Meter(a["altitude_m"]),
        pressure=Pressure.hPa(a["pressure_hpa"]),
        temperature=Temperature.Celsius(a["temperature_c"]),
        humidity=a["humidity_pct"],
        powder_t=Temperature.Celsius(a["powder_temp_c"]),
    )
    winds = [
        Wind(
            Velocity.MPS(x["speed_mps"]),
            Angular.Degree(x["direction_from_deg"]),
            None if x["until_m"] is None else Distance.Meter(x["until_m"]),
        )
        for x in spec["winds"]
    ]
    return Shot(
        ammo=ammo,
        atmo=atmo,
        weapon=weapon,
        winds=winds or None,
        look_angle=Angular.Degree(spec["look_angle_deg"]),
        relative_angle=Angular.Degree(spec["relative_angle_deg"]),
        cant_angle=Angular.Degree(spec["cant_deg"]),
    )


def make_engine(method: str, config: dict[str, Any]):
    """The oracle engine for a method: the pure-Python engine, or RK4 at a fine step for the adaptive methods."""
    cfg = dict(config)
    if method in ADAPTIVE_METHODS:
        if "cStepMultiplier" in cfg:
            raise ValueError("cStepMultiplier is not allowed in a shot config: the adaptive reference sets it")
        cfg["cStepMultiplier"] = ADAPTIVE_REFERENCE_STEP
        cls = RK4IntegrationEngine
    else:
        cls = FIXED_ENGINES[method]
    assert cls.__module__.startswith("py_ballisticcalc.engines"), cls.__module__
    return cls(cfg)


def oracle_name(method: str) -> str:
    if method in ADAPTIVE_METHODS:
        return f"python:rk4@cStepMultiplier={ADAPTIVE_REFERENCE_STEP}"
    return f"python:{method}"


# ---------------------------------------------------------------------------------------------------------------------
# Serialization of results
# ---------------------------------------------------------------------------------------------------------------------


def _f(x: float) -> float:
    x = float(x)
    if not math.isfinite(x):
        raise ValueError("non-finite number in the oracle output")
    return x


def row(t) -> dict[str, float | int]:
    return {
        "time": _f(t.time),
        "distance": _f(t.distance >> Distance.Foot),
        "height": _f(t.height >> Distance.Foot),
        "slant_height": _f(t.slant_height >> Distance.Foot),
        "drop_angle": _f(t.drop_angle >> Angular.Radian),
        "windage": _f(t.windage >> Distance.Foot),
        "windage_angle": _f(t.windage_angle >> Angular.Radian),
        "slant_distance": _f(t.slant_distance >> Distance.Foot),
        "angle": _f(t.angle >> Angular.Radian),
        "velocity": _f(t.velocity >> Velocity.FPS),
        "mach": _f(t.mach),
        "energy": _f(t.energy >> Energy.FootPound),
        "density_ratio": _f(t.density_ratio),
        "drag": _f(t.drag),
        "flag": int(t.flag),
    }


def raw_point(b) -> dict[str, float]:
    return {
        "time": _f(b.time),
        "position": [_f(b.position.x), _f(b.position.y), _f(b.position.z)],
        "velocity": [_f(b.velocity.x), _f(b.velocity.y), _f(b.velocity.z)],
        "mach": _f(b.mach),
    }


# ---------------------------------------------------------------------------------------------------------------------
# Operations: run on an engine, return (params, expected)
# ---------------------------------------------------------------------------------------------------------------------


def run_integrate(engine, shot, p):
    res = engine.integrate(
        shot, Distance.Meter(p["max_range_m"]), Distance.Meter(p["step_m"]), p["time_step_s"], p["flags"]
    )
    return {"rows": [row(t) for t in res.records]}


def run_find_apex(engine, shot, p):
    return {"row": row(engine.find_apex(shot))}


def run_find_max_range(engine, shot, p):
    dist, ang = engine.find_max_range(shot, tuple(p["angle_bracket_deg"]))
    return {"max_range": _f(dist >> Distance.Foot), "max_range_angle": _f(ang >> Angular.Radian)}


def run_zero_angle(engine, shot, p):
    return {"zero_angle": _f(engine.zero_angle(shot, Distance.Meter(p["distance_m"])) >> Angular.Radian)}


def run_find_zero_angle(engine, shot, p):
    a = engine.find_zero_angle(shot, Distance.Meter(p["distance_m"]), p["lofted"])
    return {"zero_angle": _f(a >> Angular.Radian)}


def run_zero_point(engine, shot, p):
    a, t = engine.zero_point(shot, Distance.Meter(p["distance_m"]))
    return {"zero_angle": _f(a >> Angular.Radian), "row": row(t)}


def run_find_zero_point(engine, shot, p):
    a, t = engine.find_zero_point(shot, Distance.Meter(p["distance_m"]), p["lofted"])
    return {"zero_angle": _f(a >> Angular.Radian), "row": row(t)}


def run_raw_at(engine, shot, p):
    base, t = engine.integrate_raw_at(shot, p["key"], p["value"])
    return {"raw": raw_point(base), "row": row(t)}


RUNNERS = {
    "integrate": run_integrate,
    "find_apex": run_find_apex,
    "find_max_range": run_find_max_range,
    "zero_angle": run_zero_angle,
    "find_zero_angle": run_find_zero_angle,
    "zero_point": run_zero_point,
    "find_zero_point": run_find_zero_point,
    "integrate_raw_at": run_raw_at,
}


def case_list(spec: dict[str, Any], ops: dict[str, Any]):
    """The (case name, operation, params) of a shot, independent of the method."""
    out = []
    for i in ops.get("integrate", []):
        out.append((f"integrate:{i['name']}", "integrate", {k: v for k, v in i.items() if k != "name"}))
    if ops.get("apex"):
        out.append(("find_apex", "find_apex", {}))
    if ops.get("max_range"):
        out.append(("find_max_range", "find_max_range", {"angle_bracket_deg": [0.0, 90.0]}))
    for d in ops.get("zero", []):
        out.append((f"zero_angle:{d}m", "zero_angle", {"distance_m": float(d)}))
        out.append((f"find_zero_angle:{d}m", "find_zero_angle", {"distance_m": float(d), "lofted": False}))
    zd = ops.get("zero", [])
    if zd:
        out.append((f"zero_point:{zd[0]}m", "zero_point", {"distance_m": float(zd[0])}))
        out.append((f"find_zero_point:{zd[0]}m", "find_zero_point", {"distance_m": float(zd[0]), "lofted": False}))
    for d in ops.get("lofted", []):
        out.append((f"find_zero_angle:{d}m:lofted", "find_zero_angle", {"distance_m": float(d), "lofted": True}))
        out.append((f"find_zero_point:{d}m:lofted", "find_zero_point", {"distance_m": float(d), "lofted": True}))
    for r in ops.get("raw_at", []):
        out.append((f"integrate_raw_at:{r['key']}={r['value']:g}", "integrate_raw_at", dict(r)))
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Git provenance and the document
# ---------------------------------------------------------------------------------------------------------------------


def _git(args: list[str], cwd: Path) -> str:
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def provenance(bclibc_sha: str | None) -> dict[str, str]:
    repo = Path(__file__).resolve().parent.parent
    sha = _git(["rev-parse", "HEAD"], repo) or "unknown"
    dirty = bool(_git(["status", "--porcelain", "--untracked-files=no"], repo))
    date = _git(["log", "-1", "--format=%cs"], repo) or "unknown"
    if bclibc_sha is None:
        for sub in (repo / "bclibc", repo / "py_ballisticcalc.exts" / "py_ballisticcalc_exts" / "external" / "bclibc"):
            if (sub / "src").exists():
                bclibc_sha = _git(["rev-parse", "HEAD"], sub) or None
                if bclibc_sha:
                    break
    return {
        "py_ballisticcalc_git_sha": sha + ("+dirty" if dirty else ""),
        "bclibc_git_sha": bclibc_sha or "unknown",
        "date": date,
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
    }


#: meta keys that describe where a run happened, not what it computed: ignored by --check
PROVENANCE_KEYS = (
    "py_ballisticcalc_git_sha",
    "bclibc_git_sha",
    "date",
    "python_version",
    "python_implementation",
    "platform",
)


def shot_cases(item: tuple[dict[str, Any], dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], float]:
    """All cases of one catalog shot (a process-pool task: the oracle is pure Python and slow)."""
    warnings.simplefilter("ignore")  # the spec warns about launch angles of the zero search that never come down
    spec, ops = copy.deepcopy(item[0]), item[1]
    started = time.time()
    if spec["id"] in ELEVATIONS:
        spec["weapon"]["zero_elevation_deg"] = ELEVATIONS[spec["id"]]
    shot_obj = build_shot(spec)
    cases: list[dict[str, Any]] = []
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    for name, op, params in case_list(spec, ops):
        for method in ACTIVE_METHODS:
            # the three adaptive methods share one reference computation per case
            key = (name, "reference" if method in ADAPTIVE_METHODS else method)
            if key not in cache:
                engine = make_engine(method, spec["config"])
                try:
                    cache[key] = RUNNERS[op](engine, shot_obj, params)
                except Exception as exc:  # a shot the oracle cannot answer is a catalog bug: say which
                    raise RuntimeError(
                        f"oracle failed: {spec['id']}/{method}/{name}: {type(exc).__name__}: {exc}"
                    ) from exc
            cases.append(
                {
                    "id": f"{spec['id']}/{method}/{name}",
                    "shot": spec["id"],
                    "method": method,
                    "op": op,
                    "params": params,
                    "oracle": oracle_name(method),
                    "tolerance": "adaptive" if method in ADAPTIVE_METHODS else "fixed",
                    "expected": cache[key],
                }
            )
    return spec, cases, time.time() - started


def generate(
    bclibc_sha: str | None = None, only: str | None = None, verbose: bool = False, jobs: int = 1
) -> dict[str, Any]:
    items = [(s, o) for s, o in CATALOG if not only or only in s["id"]]
    results = []
    if jobs > 1:
        import multiprocessing

        with multiprocessing.get_context("fork").Pool(jobs) as pool:
            for res in pool.imap(shot_cases, items):  # imap keeps the catalog order
                results.append(res)
                if verbose:
                    print(f"{res[0]['id']}: {len(res[1])} cases, {res[2]:.1f}s", file=sys.stderr, flush=True)
    else:
        for item in items:
            res = shot_cases(item)
            results.append(res)
            if verbose:
                print(f"{res[0]['id']}: {len(res[1])} cases, {res[2]:.1f}s", file=sys.stderr, flush=True)
    shots = [r[0] for r in results]
    cases = [c for r in results for c in r[1]]
    meta = {
        "schema_version": SCHEMA_VERSION,
        "generator": "tools/gen_convergence.py",
        "generator_version": GENERATOR_VERSION,
        **provenance(bclibc_sha),
        "oracle": "pure-Python engines of py_ballisticcalc (py_ballisticcalc.engines); never the ctypes or Cython wrappers",
        "adaptive_reference_step": ADAPTIVE_REFERENCE_STEP,
        "coriolis": "excluded (latitude and azimuth are never set; core and spec differ on purpose, C13b)",
        "units": {
            "inputs": "the key suffix is the unit: _m metres, _mps metres/second, _in inches, _gr grains, _deg degrees, _hpa hPa, _c Celsius, _pct percent",
            "expected": "feet (distance, height, slant_height, windage, slant_distance, max_range, raw position), seconds, feet/second "
            "(velocity, raw velocity, raw mach = speed of sound), radians (all angles), foot-pounds (energy), mach and density_ratio, drag dimensionless",
            "flags": "TrajFlag bit mask: ZERO_UP 1, ZERO_DOWN 2, MACH 4, RANGE 8, APEX 16",
        },
        "tolerance_policy": POLICY,
    }
    return {
        "meta": meta,
        "field_kinds": FIELD_KINDS,
        "tolerances": TOLERANCES,
        "shots": shots,
        "cases": cases,
    }


def dumps(doc: dict[str, Any]) -> str:
    """Stable text: insertion-ordered keys, ``repr`` floats (json's float format), one case per line group."""
    return json.dumps(doc, indent=1, ensure_ascii=True, allow_nan=False) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# --check
# ---------------------------------------------------------------------------------------------------------------------


def _strip(doc: dict[str, Any]) -> dict[str, Any]:
    doc = copy.deepcopy(doc)
    for k in PROVENANCE_KEYS:
        doc["meta"].pop(k, None)
    return doc


def _walk_diff(a: Any, b: Any, rtol: float, path: str, out: list[str]) -> None:
    if len(out) >= 20:
        return
    if isinstance(a, dict) and isinstance(b, dict):
        if list(a) != list(b):
            out.append(f"{path}: keys differ: {list(a)} != {list(b)}")
            return
        for k in a:
            _walk_diff(a[k], b[k], rtol, f"{path}/{k}", out)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: length {len(a)} != {len(b)}")
            return
        for i, (x, y) in enumerate(zip(a, b)):
            _walk_diff(x, y, rtol, f"{path}[{i}]", out)
    elif isinstance(a, float) and isinstance(b, float):
        if a != b and abs(a - b) > rtol * max(abs(a), abs(b)) + 1e-300:
            out.append(f"{path}: {a!r} != {b!r}")
    elif a != b:
        out.append(f"{path}: {a!r} != {b!r}")


def check(directory: Path, rtol: float, bclibc_sha: str | None, jobs: int = 1) -> int:
    path = directory / FIXTURE_NAME
    if not path.exists():
        print(f"missing: {path}", file=sys.stderr)
        return 2
    stored = json.loads(path.read_text())
    fresh = generate(bclibc_sha, jobs=jobs)
    a, b = _strip(stored), _strip(fresh)
    if json.dumps(a, indent=1) == json.dumps(b, indent=1):
        print(
            f"OK: {path} is identical to the regenerated fixture ({len(fresh['cases'])} cases; provenance keys ignored)"
        )
        return 0
    diffs: list[str] = []
    _walk_diff(a, b, rtol, "", diffs)
    if not diffs:
        print(f"OK: {path} matches the regenerated fixture within rtol={rtol:g} (bytes differ: another libm?)")
        return 0
    print(
        f"DIFFERENT: {path} does not match the regenerated fixture (rtol={rtol:g}); first differences:", file=sys.stderr
    )
    for d in diffs:
        print("  " + d, file=sys.stderr)
    return 1


def suggest() -> None:
    """Dev aid: the RK4 sighting-in elevation of every catalog shot, to paste into the catalog."""
    for spec, ops in CATALOG:
        zeros = ops.get("zero") or [100]
        shot = build_shot(spec)
        engine = RK4IntegrationEngine(spec["config"])
        try:
            a = engine.zero_angle(shot, Distance.Meter(zeros[0])) >> Angular.Degree
            print(
                f"{spec['id']:24s} zero at {zeros[0]} m -> elevation {a - spec['look_angle_deg']:.3f} deg (look {spec['look_angle_deg']})"
            )
        except (ValueError, RuntimeError, ArithmeticError) as exc:
            print(f"{spec['id']:24s} {type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--out", type=Path, help="directory to write convergence.json into")
    g.add_argument("--check", type=Path, metavar="DIR", help="regenerate and compare with DIR/convergence.json")
    g.add_argument("--suggest", action="store_true", help="print sighting-in elevations of the catalog (dev aid)")
    ap.add_argument(
        "--rtol",
        type=float,
        default=0.0,
        help="--check: accept numbers equal within this relative tolerance (default: exact)",
    )
    ap.add_argument(
        "--bclibc-sha", help="recorded in meta (default: the sha of the bclibc submodule checkout, if present)"
    )
    ap.add_argument(
        "--only", help="--out: only the shots whose id contains this text (dev aid; do not commit the result)"
    )
    ap.add_argument("--methods", help="--out: comma-separated subset of methods (dev aid; do not commit the result)")
    ap.add_argument(
        "-j", "--jobs", type=int, default=1, help="shots computed in parallel (the output does not depend on it)"
    )
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    if args.methods:
        global ACTIVE_METHODS
        ACTIVE_METHODS = tuple(args.methods.split(","))
    if args.suggest:
        suggest()
        return 0
    if args.check:
        return check(args.check, args.rtol, args.bclibc_sha, args.jobs)
    doc = generate(args.bclibc_sha, args.only, args.verbose, args.jobs)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / FIXTURE_NAME).write_text(dumps(doc))
    print(f"wrote {args.out / FIXTURE_NAME}: {len(doc['shots'])} shots, {len(doc['cases'])} cases", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
