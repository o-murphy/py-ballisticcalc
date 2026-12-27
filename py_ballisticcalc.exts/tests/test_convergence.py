"""Convergence of the Cython engines (py_ballisticcalc_exts over the bclibc C ABI) with the Python spec.

The fixture ``convergence.json`` (bclibc ``tests/convergence/``, README there) holds shots and, for every integration
method and operation, the numbers the pure-Python engines of py_ballisticcalc produce, with the tolerance each must meet.
This test runs every case on the matching ``Cythonized<Method>IntegrationEngine`` and compares the numbers.  A case that
fails is a disagreement between the C core and the spec: do not loosen the tolerance to hide it, report it.

Where the fixture is looked for: ``$PY_BALLISTICCALC_CONVERGENCE_DIR`` (a directory with ``convergence.json``), else
the repository's bclibc submodule (``<repo>/bclibc`` or the extensions package's ``external/bclibc``), at
``tests/convergence``.  A missing fixture skips the tests, with the reason; with ``CI`` set it fails them instead, so
that the check can never be skipped silently there.  A missing compiled extension is handled by the ``engines`` fixture in
the same way.

This file mirrors ``py_ballisticcalc.ctypes/tests/test_convergence.py`` (the comparison, the findings and the case loop are
the same code; keep the two in step).  It is a copy, not a shared module, because each wrapper's test folder is collected
on its own (the wheel tests of one package must not import files of the other).  Only the engine construction and the
extension import differ.  Every operation of the fixture exists on the Cython engines; ``UNSUPPORTED_OPS`` lists the
ones that would be skipped (documented, never faked) and is empty.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

ENV_DIR = "PY_BALLISTICCALC_CONVERGENCE_DIR"
FIXTURE_NAME = "convergence.json"
SUPPORTED_SCHEMA = 1

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
_SUBMODULES = (
    REPO / "bclibc",
    REPO / "py_ballisticcalc.exts" / "py_ballisticcalc_exts" / "external" / "bclibc",
)


def fixture_dir() -> Path | None:
    """The directory with convergence.json, or None."""
    override = os.environ.get(ENV_DIR)
    if override:
        return Path(override)
    for sub in _SUBMODULES:
        if (sub / "tests" / "convergence" / FIXTURE_NAME).exists():
            return sub / "tests" / "convergence"
    return None


def _load():
    directory = fixture_dir()
    if directory is None:
        return None, f"no {FIXTURE_NAME}: set {ENV_DIR} or init the bclibc submodule (tests/convergence)"
    path = directory / FIXTURE_NAME
    if not path.exists():
        return None, f"{path} does not exist"
    doc = json.loads(path.read_text())
    if doc["meta"]["schema_version"] != SUPPORTED_SCHEMA:
        raise AssertionError(
            f"convergence.json schema {doc['meta']['schema_version']}, this test reads {SUPPORTED_SCHEMA}"
        )
    return doc, ""


DOC, MISSING_REASON = _load()
IN_CI = os.environ.get("CI", "").lower() in ("1", "true", "yes")

ENGINE_NAMES = {
    "euler": "CythonizedEulerIntegrationEngine",
    "rk4": "CythonizedRK4IntegrationEngine",
    "verlet": "CythonizedVelocityVerletIntegrationEngine",
    "rkck": "CythonizedCashKarpIntegrationEngine",
    "dopri": "CythonizedDormandPrinceIntegrationEngine",
    "tsitouras": "CythonizedTsitourasIntegrationEngine",
}

# Operations of the fixture that the Cython engines do not expose: such cases are skipped, with this reason.  Empty: the
# engines provide integrate, zero_angle, find_zero_angle, zero_point, find_zero_point, integrate_raw_at, find_apex and
# find_max_range (with the engine's own tolerances, which the shot's ``config`` sets).
UNSUPPORTED_OPS: dict[str, str] = {}


# --------------------------------------------------------------------------------------------------------------------
# Shot spec -> py_ballisticcalc objects (independent of the generator's builder: raw units only)
# --------------------------------------------------------------------------------------------------------------------


def build_shot(spec: dict):
    from py_ballisticcalc import Ammo, Atmo, DragModel, Shot, TableG1, TableG7, Weapon, Wind
    from py_ballisticcalc.drag_model import DragDataPoint
    from py_ballisticcalc.unit import Angular, Distance, Pressure, Temperature, Velocity, Weight

    b = spec["bullet"]
    table = {"G1": TableG1, "G7": TableG7}.get(b["drag_model"])
    if table is None:
        assert b["drag_model"] == "custom", b["drag_model"]
        table = [DragDataPoint(m, cd) for m, cd in b["drag_table"]]
    dm = DragModel(
        b["bc"],
        table,
        weight=Weight.Grain(b["weight_gr"]),
        diameter=Distance.Inch(b["diameter_in"]),
        length=Distance.Inch(b["length_in"]),
    )
    mv = Velocity.MPS(spec["muzzle_velocity_mps"])
    p = spec["powder"]
    if p["use_sensitivity"]:
        ammo = Ammo(
            dm,
            mv=mv,
            powder_temp=Temperature.Celsius(p["baseline_powder_temp_c"]),
            temp_modifier=p["temp_modifier_per_15c"],
            use_powder_sensitivity=True,
        )
    else:
        ammo = Ammo(dm, mv=mv)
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


# --------------------------------------------------------------------------------------------------------------------
# Results -> the fixture's expected structure
# --------------------------------------------------------------------------------------------------------------------


def _row(t) -> dict:
    from py_ballisticcalc.unit import Angular, Distance, Energy, Velocity

    return {
        "time": t.time,
        "distance": t.distance >> Distance.Foot,
        "height": t.height >> Distance.Foot,
        "slant_height": t.slant_height >> Distance.Foot,
        "drop_angle": t.drop_angle >> Angular.Radian,
        "windage": t.windage >> Distance.Foot,
        "windage_angle": t.windage_angle >> Angular.Radian,
        "slant_distance": t.slant_distance >> Distance.Foot,
        "angle": t.angle >> Angular.Radian,
        "velocity": t.velocity >> Velocity.FPS,
        "mach": t.mach,
        "energy": t.energy >> Energy.FootPound,
        "density_ratio": t.density_ratio,
        "drag": t.drag,
        "flag": int(t.flag),
    }


def _raw(b) -> dict:
    return {
        "time": b.time,
        "position": [b.position.x, b.position.y, b.position.z],
        "velocity": [b.velocity.x, b.velocity.y, b.velocity.z],
        "mach": b.mach,
    }


def run_case(engine, shot, case: dict) -> dict:
    """Run the operation of `case` on `engine`; the result has the shape of ``case["expected"]``."""
    from py_ballisticcalc.unit import Angular, Distance

    op, p = case["op"], case["params"]
    if op == "integrate":
        res = engine.integrate(
            shot, Distance.Meter(p["max_range_m"]), Distance.Meter(p["step_m"]), p["time_step_s"], p["flags"]
        )
        return {"rows": [_row(t) for t in res.records]}
    if op == "find_apex":
        return {"row": _row(engine.find_apex(shot))}
    if op == "find_max_range":
        dist, ang = engine.find_max_range(shot, tuple(p["angle_bracket_deg"]))
        return {"max_range": dist >> Distance.Foot, "max_range_angle": ang >> Angular.Radian}
    if op == "zero_angle":
        return {"zero_angle": engine.zero_angle(shot, Distance.Meter(p["distance_m"])) >> Angular.Radian}
    if op == "find_zero_angle":
        return {
            "zero_angle": engine.find_zero_angle(shot, Distance.Meter(p["distance_m"]), p["lofted"]) >> Angular.Radian
        }
    if op == "zero_point":
        a, t = engine.zero_point(shot, Distance.Meter(p["distance_m"]))
        return {"zero_angle": a >> Angular.Radian, "row": _row(t)}
    if op == "find_zero_point":
        a, t = engine.find_zero_point(shot, Distance.Meter(p["distance_m"]), p["lofted"])
        return {"zero_angle": a >> Angular.Radian, "row": _row(t)}
    if op == "integrate_raw_at":
        base, t = engine.integrate_raw_at(shot, p["key"], p["value"])
        return {"raw": _raw(base), "row": _row(t)}
    raise AssertionError(f"unknown operation {op!r}")


# --------------------------------------------------------------------------------------------------------------------
# Comparison
# --------------------------------------------------------------------------------------------------------------------

_RAW_KINDS = {"time": "raw_time", "position": "raw_position", "velocity": "raw_velocity", "mach": "raw_mach"}


def compare(actual, expected, path: str, doc: dict, tol: dict, out: list) -> None:
    """Append (path, actual, expected, error, allowed) for every number outside its tolerance (flags and counts exactly)."""
    if isinstance(expected, dict):
        assert set(actual) == set(expected), f"{path}: fields {sorted(actual)} != {sorted(expected)}"
        for key, value in expected.items():
            compare(actual[key], value, f"{path}.{key}", doc, tol, out)
        return
    if isinstance(expected, list):
        if len(actual) != len(expected):
            out.append((f"{path} (length)", len(actual), len(expected), math.inf, 0.0))
            return
        for i, (a, e) in enumerate(zip(actual, expected)):
            compare(a, e, f"{path}[{i}]", doc, tol, out)
        return
    field = path.rsplit(".", 1)[-1].split("[")[0]
    if field == "flag":
        if actual != expected:
            out.append((path, actual, expected, math.inf, 0.0))
        return
    parent = path.split(".")
    kind_key = field
    if ".raw." in path or path.startswith("raw."):
        kind_key = _RAW_KINDS[parent[parent.index("raw") + 1].split("[")[0]]
    kind = doc["field_kinds"][kind_key]
    t = tol[kind]
    allowed = t["abs"] + t["rel"] * abs(expected)
    error = abs(actual - expected)
    if not (error <= allowed):  # also catches NaN
        out.append((path, actual, expected, error, allowed))


def check_case(engine, doc: dict, case: dict, shots: dict) -> list:
    actual = run_case(engine, build_shot(shots[case["shot"]]), case)
    out: list = []
    compare(actual, case["expected"], "", doc, doc["tolerances"][case["tolerance"]], out)
    return out


# --------------------------------------------------------------------------------------------------------------------
# Known disagreements with the spec (findings)
# --------------------------------------------------------------------------------------------------------------------
#
# A mismatch that belongs to a finding below does not fail ``test_convergence``; it is asserted, case by case, by
# ``test_known_disagreement``, which is a STRICT xfail: while the core still disagrees it is reported as xfailed, and as
# soon as the core agrees with the spec it fails ("XPASS(strict)") so that the entry is removed. Nothing is hidden by a
# looser tolerance: the numbers of the fixture and its tolerances are the same for every wrapper. To see them as plain
# failures, empty FINDINGS.


class Finding(NamedTuple):
    id: str
    reason: str
    applies: Callable[[dict], bool]  # the case is affected
    covers: Callable[[str, dict], bool]  # this mismatch path of the case belongs to the finding


def _has_row_data(case: dict) -> bool:
    return any(k in case["expected"] for k in ("rows", "row", "raw"))


FINDINGS = [
    Finding(
        "density-ratio-row-altitude",
        "TrajectoryData.density_ratio of a row is evaluated by bclibc at the launch-relative height "
        "(traj_data.cpp: update_density_factor_and_mach_for_altitude(range_vector.y)) instead of alt0 + y as the "
        "Python spec does (ShotProps.get_density_and_mach_for_altitude); wrong for every shot whose altitude is not 0",
        lambda c: SHOTS[c["shot"]]["atmo"]["altitude_m"] != 0 and _has_row_data(c),
        lambda path, c: path.endswith(".density_ratio"),
    ),
    Finding(
        "adaptive-stop-overshoot",
        "a flight that ends on cMinimumAltitude or cMinimumVelocity is carried by the adaptive engines to the end of "
        "the last accepted (large) step, where the spec stops within one small step of the limit: the last row is off "
        "by up to ~10 % in a steep downhill shot, and tsitouras emits one more range row past the speed limit",
        lambda c: (
            c["op"] == "integrate"
            and c["shot"] in ("steep_down_45", "min_velocity_stop")
            and c["tolerance"] == "adaptive"
        ),
        lambda path, c: path.startswith(".rows"),
    ),
    Finding(
        "rkck-wind-segments",
        "Cash-Karp (rkck) carries the wrong crosswind across the wind segment boundaries of multi_wind (windage 1.5 ft "
        "against -0.04 ft at 900 m); dopri and tsitouras agree with the spec within a few mm",
        lambda c: c["method"] == "rkck" and c["shot"] == "multi_wind" and _has_row_data(c),
        lambda path, c: bool(re.search(r"windage(_angle)?$|\.raw\.(position|velocity)\[2\]$", path)),
    ),
    Finding(
        "rkck-time-rows-past-range",
        "Cash-Karp emits a time row after the range limit (a row at 741 ft for a 656 ft limit): its last step overshoots "
        "the limit and the time rows of that step are not cut at it",
        lambda c: c["method"] == "rkck" and c["shot"] == "pistol_subsonic" and c["id"].endswith("integrate:time_rows"),
        lambda path, c: path == ".rows (length)",
    ),
]


def split_mismatches(case: dict, bad: list) -> tuple[list, dict[str, list]]:
    """The mismatches that no finding explains, and those each finding explains."""
    unexplained, explained = [], {}
    for item in bad:
        for f in FINDINGS:
            if f.applies(case) and f.covers(item[0], case):
                explained.setdefault(f.id, []).append(item)
                break
        else:
            unexplained.append(item)
    return unexplained, explained


def describe(case: dict, bad: list) -> str:
    bad = sorted(bad, key=lambda b: -(b[3] / b[4] if b[4] else math.inf))
    lines = [
        f"{path or '<root>'}: actual {a!r} expected {e!r} |err| {err:.3e} > allowed {allowed:.3e}"
        for path, a, e, err, allowed in bad[:8]
    ]
    return (
        f"{case['id']} ({case['tolerance']} tolerance, oracle {case['oracle']}): {len(bad)} value(s) outside tolerance\n"
        + "\n".join(lines)
    )


# --------------------------------------------------------------------------------------------------------------------
# The tests
# --------------------------------------------------------------------------------------------------------------------

CASES = DOC["cases"] if DOC else []
SHOTS = {s["id"]: s for s in DOC["shots"]} if DOC else {}


def test_fixture_available():
    """The fixture is there (skipped locally, failed in CI, when it is not)."""
    if DOC is None:
        (pytest.fail if IN_CI else pytest.skip)(f"convergence fixture missing: {MISSING_REASON}")
    assert CASES, "convergence.json has no cases"
    assert {c["method"] for c in CASES} == set(ENGINE_NAMES), "the fixture must cover all six methods"
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)), "case ids are not unique"


@pytest.fixture(scope="module")
def engines():
    """One engine per (method, config) for the whole module (every call uploads its own shot).

    Only "the extension is not built here" skips; with ``CI`` (or ``CIBUILDWHEEL``) set it fails instead, so that the
    check can never be skipped silently where the wheel under test carries the extension.
    """
    try:
        import py_ballisticcalc_exts as pkg
    except ImportError as exc:
        (pytest.fail if IN_CI or os.environ.get("CIBUILDWHEEL") else pytest.skip)(
            f"py_ballisticcalc_exts is not built here: {exc}"
        )

    made = {}

    def get(method: str, config: dict):
        key = (method, json.dumps(config, sort_keys=True))
        if key not in made:
            made[key] = getattr(pkg, ENGINE_NAMES[method])(config)
        return made[key]

    yield get


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_convergence(case, engines):
    """The Cython engine reproduces the spec within the tolerance of the case (known disagreements aside)."""
    if case["op"] in UNSUPPORTED_OPS:
        pytest.skip(f"{case['op']}: {UNSUPPORTED_OPS[case['op']]}")
    bad = check_case(engines(case["method"], SHOTS[case["shot"]]["config"]), DOC, case, SHOTS)
    unexplained, _ = split_mismatches(case, bad)
    if unexplained:
        pytest.fail(describe(case, unexplained))


_KNOWN = [
    pytest.param(f, c, id=f"{f.id}::{c['id']}", marks=pytest.mark.xfail(strict=True, reason=f.reason))
    for f in FINDINGS
    for c in CASES
    if f.applies(c)
]


@pytest.mark.parametrize("finding, case", _KNOWN)
def test_known_disagreement(finding, case, engines):
    """Strict xfail: the core still disagrees with the spec here. Passing means it was fixed: drop the finding."""
    if case["op"] in UNSUPPORTED_OPS:
        pytest.skip(f"{case['op']}: {UNSUPPORTED_OPS[case['op']]}")
    bad = check_case(engines(case["method"], SHOTS[case["shot"]]["config"]), DOC, case, SHOTS)
    explained = [b for b in bad if finding.covers(b[0], case)]
    assert not explained, describe(case, explained)
