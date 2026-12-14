# Architecture Overview

**Goals**

- Keep a compact, well-tested ballistic calculator.
- Provide multiple integration engines (pure-Python and Cython-accelerated engines).
- Expose consistent APIs and event semantics (zero crossings, Mach crossing, apex) across engines.

## High-level layers

### 1. Public API
- [`Calculator`][py_ballisticcalc.interface.Calculator] is the top-level interface used by most clients.

### 2. Scene / shot description
- [py_ballisticcalc.shot.Shot][] captures the shot parameters: `ammo`, `weapon`, `look_angle`, `relative_angle`, `wind` and atmosphere.
- [Ammo][py_ballisticcalc.munition.Ammo], [Weapon][py_ballisticcalc.munition.Weapon], and [Atmo][py_ballisticcalc.conditions.Atmo] live in `py_ballisticcalc.munition.py` and `py_ballisticcalc.conditions.py`.

### 3. Drag model
- [py_ballisticcalc.drag_model][] and [py_ballisticcalc.drag_tables][] provide the drag lookup and interpolation used by the integrators.

### 4. Integration engines
- Engines implement [EngineProtocol][py_ballisticcalc.generics.engine.EngineProtocol] (see `py_ballisticcalc.generics.engine`).
- Cython engines are compiled in `py_ballisticcalc.exts/py_ballisticcalc_exts` for performance.  They are a thin wrapper over the public C ABI (v3) of the `bclibc` core (`bclibc/ffi/bclibc_ffi.h`, the git submodule in `py_ballisticcalc_exts/external/bclibc`): each engine object holds an opaque `BCLIBCFFI_Engine` handle, and the integration, the event filter and the search helpers run in the C++ core. See `engines.pyx` and `base_engine.pyx` for the engine implementations and [Cython Notes](cython.md#the-wrapper-over-the-c-abi) for the wrapper rules.
  
### 5. Trajectory data and events
- `py_ballisticcalc.trajectory_data.py` defines [`TrajFlag`][py_ballisticcalc.trajectory_data.TrajFlag], [`BaseTrajData`][py_ballisticcalc.trajectory_data.BaseTrajData], [`TrajectoryData`][py_ballisticcalc.trajectory_data.TrajectoryData], and [`HitResult`][py_ballisticcalc.trajectory_data.HitResult].
- [`TrajFlag`][py_ballisticcalc.trajectory_data.TrajFlag] event flags include: `ZERO_UP`, `ZERO_DOWN`, `MACH`, `RANGE`, `APEX`. Scheduled samples and physical events are separate rows, even when their timestamps are close.
- [py_ballisticcalc.engines.base_engine.TrajectoryDataFilter][]:
    - Converts raw step samples to recorded `TrajectoryData` rows.
    - Handles sampling by range/time.
    - Detects `TrajFlag` events and performs interpolation for precise event timestamps/values.
    - Emits event and scheduled-sample rows independently from each accepted step.

### 6. Search helpers
- The engine provides root-finding and search helpers implemented on top of the `integrate()` method:
    - `zero_angle`, which falls back on the more computationally demanding but reliable `find_zero_angle`, finds `barrel_elevation` to hit a sight distance.
    - `find_max_range` finds angle that maximizes slant range.
    - `find_apex` finds the apex, which is where vertical velocity crosses from positive to negative.
- To ensure parity between engines, the compiled engines run the same algorithms in the `bclibc` core (the Python spec in `tests/` is the authority and is run against every engine), temporarily relaxing termination constraints where needed.

## Integration details & parity
- Python engines produce rows with the Python [py_ballisticcalc.engines.base_engine.TrajectoryDataFilter][]; the Cython engines produce the same rows with the equivalent filter of the `bclibc` core, and return the dense [BaseTrajData][py_ballisticcalc.trajectory_data.BaseTrajData] steps (`dense_output=True`) from the core's trajectory sequence. The spec tests keep both paths identical.
