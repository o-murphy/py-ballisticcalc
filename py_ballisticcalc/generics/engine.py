"""Engine protocol module for py_ballisticcalc.

This module defines the EngineProtocol type protocol that all ballistic
calculation engines must implement. The protocol specifies the interface
for integrating trajectories, finding zeroing angles, and locating the
apex, the maximum range and a raw trajectory point, enabling interchangeable
engine implementations throughout the library.

The EngineProtocol uses Python's typing.Protocol to define a structural
type that engine classes must conform to, ensuring consistent behavior
across different engine implementations while allowing for various
computational approaches and optimizations.

Classes:
    EngineProtocol: Type protocol for ballistic calculation engines

Type Variables:
    ConfigT: Configuration type for the engine (covariant)

Note:
    All engine implementations must provide the eight methods (integrate, zero_angle, zero_point,
    find_zero_angle, find_zero_point, find_apex, find_max_range and integrate_raw_at) with the signatures
    specified in this protocol to ensure compatibility with the Calculator interface and other library
    components.
"""

from typing import Any, Protocol, TypeVar, runtime_checkable

from py_ballisticcalc.shot import Shot
from py_ballisticcalc.trajectory_data import HitResult, TrajectoryData, TrajFlag
from py_ballisticcalc.unit import Angular, Distance

__all__ = ["ConfigT", "EngineProtocol"]


@runtime_checkable
class EngineProtocol(Protocol):
    """Protocol defining the interface for ballistic trajectory calculation engines.

    This protocol outlines the methods that any concrete ballistic engine
    implementation should provide to perform trajectory calculations,
    retrieve drag model information, and determine zeroing angles for firearms.

    All engines implementing this protocol can be used interchangeably with
    the Calculator interface, enabling a modular architecture for different
    numerical integration methods and calculation approaches.

    Type Parameters:
        ConfigT: The configuration type used by this engine implementation.
                 Must be covariant to support configuration inheritance.

    Required Methods:
        - integrate: Perform ballistic trajectory calculation.
        - zero_angle / find_zero_angle: Calculate a zero angle.
        - zero_point / find_zero_point: Calculate a zero angle and retain its
          terminal trajectory point.
        - find_apex: Find the apex of the trajectory.
        - find_max_range: Find the maximum slant range and the launch angle that reaches it.
        - integrate_raw_at: Integrate until a raw key (time, position, velocity, mach) reaches a value
          and return the point where it does.

    Examples:
        ```python
        from py_ballisticcalc.engines.base_engine import BaseEngineConfigDict

        class MyEngine(EngineProtocol):
            def __init__(self, config: BaseEngineConfigDict):
                self.config = config

            def integrate(self, shot_info, max_range, **kwargs):
                # Implementation here
                pass

            def zero_angle(self, shot_info, distance):
                # Implementation here
                pass

            def zero_point(self, shot_info, distance):
                # Implementation here
                pass

            def find_zero_angle(self, shot_info, distance, lofted=False):
                # Implementation here
                pass

            def find_zero_point(self, shot_info, distance, lofted=False):
                # Implementation here
                pass

            def find_apex(self, shot_info):
                # Implementation here
                pass

            def find_max_range(self, shot_info, angle_bracket_deg=(0, 90)):
                # Implementation here
                pass

            def integrate_raw_at(self, shot_info, key_attribute, target_value):
                # Implementation here
                pass

        config = BaseEngineConfigDict(cStepMultiplier=1.0)
        engine = MyEngine(config)
        isinstance(engine, EngineProtocol)  # True
        ```

    See Also:
        - py_ballisticcalc.engines.base_engine.BaseIntegrationEngine: Base implementation
        - py_ballisticcalc.interface.Calculator: Uses EngineProtocol implementations

    Note:
        This protocol uses structural subtyping (duck typing) which means any class
        that implements the required methods will be considered compatible, even if
        it doesn't explicitly inherit from EngineProtocol. The @runtime_checkable
        decorator enables isinstance() checks at runtime, and checks only that all eight
        methods exist, not their signatures.

        The method bodies below are stubs: a class that inherits EngineProtocol explicitly
        (as in the example above) and does not override a method silently inherits the stub, which
        does nothing and returns None.  Override all eight, or do not inherit (structural typing is enough).
    """

    def integrate(
        self,
        shot_info: Shot,
        max_range: Distance,
        dist_step: Distance | None = None,
        time_step: float = 0.0,
        filter_flags: TrajFlag | int = TrajFlag.NONE,
        dense_output: bool = False,
        **kwargs: Any,
    ) -> HitResult:
        """Perform ballistic trajectory calculation from shot parameters to maximum range.

        This method integrates the projectile's equations of motion to generate
        a complete trajectory from muzzle to the specified maximum range, accounting
        for gravitational acceleration, atmospheric drag, and environmental conditions.

        Args:
            shot_info: Complete shot configuration containing projectile data,
                      environmental conditions, sight configuration, and firing
                      parameters. Must include muzzle velocity, ballistic coefficient,
                      atmospheric conditions, and sight height information.
            max_range: Maximum distance for trajectory calculation. The integration
                      continues until the projectile reaches this range or impacts the ground.
            dist_step: Distance interval between trajectory data points. If None,
                      engine uses default step size for optimal accuracy/performance balance.
            time_step: Time interval for integration steps. Zero means engine
                      determines optimal step size automatically.
            filter_flags: Trajectory flags to control which data points are included
                         in the output. Use TrajFlag values to filter specific conditions.
            dense_output: If True, return trajectory data at every integration step.
                         If False, return data only at specified distance intervals.
            **kwargs: Additional engine-specific parameters for specialized calculations.

        Returns:
            HitResult: Complete trajectory calculation parameters and results.

        Raises:
            ValueError: If shot_info contains invalid or inconsistent parameters.
            RuntimeError: If the numerical integration fails to converge.
            OutOfRangeError: If the requested max_range exceeds computational limits.

        Mathematical Background:
            The integration solves the vector differential equation for projectile
            motion under the influence of gravity and atmospheric drag:
            ```
            dV/dt = D * |V| * (V - W) - g

            Where:
            - V = (v_x, v_y, v_z) is velocity relative to the ground
            - W = (w_x, w_y, w_z) is wind velocity vector relative to the ground
            - D = drag factor, which is a function of velocity, atmosphere, and
                    projectile characteristics that include shape and mass
            - g is gravitational acceleration
            ```

        Typical implementation steps:
            1. Initialize state vectors from shot_info parameters
            2. Set up integration bounds and step size parameters
            3. Begin numerical integration loop using chosen method
            4. At each step, calculate drag forces from atmospheric conditions
            5. Update position and velocity using integration formulae
            6. Check termination conditions (range limit, ground impact)
            7. Store trajectory points at specified intervals
            8. Return complete trajectory data structure
        """
        ...

    def zero_angle(self, shot_info: Shot, distance: Distance) -> Angular:
        """Calculate launch angle required to hit target at specified distance.

        Args:
            shot_info: Complete shot configuration containing projectile data,
                      environmental conditions, sight configuration, and target
                      information. Must include muzzle velocity, ballistic coefficient,
                      atmospheric conditions, sight height, and target height.
            distance: Horizontal distance to target. Must be within the effective
                     range of the projectile under the given conditions.

        Returns:
            Angular: Launch angle required to hit the target.

        Raises:
            ValueError: If shot_info contains invalid parameters.
            ZeroFindingError: If the iterative algorithm fails to converge.
            OutOfRangeError: If the target distance exceeds maximum effective range.

        Note:
            Edge cases (the Python and the native engines agree): a distance shorter than 0.01 ft returns the
            look angle (the shot is not aimed: the zero cannot be measured that close); a target closer than
            about `2 * max(|sight height * cos(cant)|, calc step)` is solved geometrically (straight line, no
            gravity or drag); a negative distance is not supported (aim backwards with the look angle) and raises
            `ZeroFindingError`.  Cant is part of the shot: the sight height is rotated by it, the solver keeps
            the shot's barrel azimuth, and the returned angle is the barrel elevation for that shot, which hits
            the line of sight at the target.

        Note:
            This method returns the lower of the two ballistic solutions hit a target point.
            To get the higher ("lofted") solution we have been adding a .find_zero_angle()
            method that offers a `lofted: bool` parameter to select between the two.

        Mathematical Background:
            The method solves the equation `f(θ) = 0` where:
            ```
            f(θ) = y(target_distance, θ) - target_height

            Where y(x, θ) is the trajectory height function at distance x for
            launch angle θ. This requires iterative solution since the trajectory
            equation cannot be solved analytically for arbitrary drag functions.
            ```

        Typical implementation approach:
            1. Establish reasonable bounds for elevation angle search
            2. Define target function: trajectory_height(distance) - target_height
            3. Use root-finding algorithm (bisection, Newton, etc.)
            4. For each iteration, calculate trajectory to target distance
            5. Evaluate height difference at target distance
            6. Adjust angle estimate based on convergence strategy
            7. Continue until convergence tolerance is met
            8. Return final angle estimate
        """
        ...

    def zero_point(self, shot_info: Shot, distance: Distance) -> tuple[Angular, TrajectoryData]:
        """Calculate the lower zero and return its angle and terminal point.

        The returned point is the terminal ``RANGE`` point evaluated by the
        successful zero-finding iteration; implementations must not perform a
        separate final trajectory integration to obtain it.

        Args:
            shot_info: Complete shot configuration used for the zero solve.
            distance: Slant distance from the sight to the requested zero point.

        Returns:
            A pair of the lower-arc barrel elevation and the corresponding
            terminal trajectory point.

        Raises:
            SolverRuntimeError: If a zero-angle fast path did not evaluate a
                trajectory point.
        """
        ...

    def find_zero_angle(self, shot_info: Shot, distance: Distance, lofted: bool = False) -> Angular:
        """Calculate the lower or lofted zero angle at a specific distance.

        Args:
            shot_info: Complete shot configuration used for the zero solve.
            distance: Slant distance from the sight to the requested zero point.
            lofted: If True, select the higher trajectory that reaches the
                zero point; otherwise select the lower trajectory.

        Note:
            Edge cases (the Python and the native engines agree): a distance shorter than 0.01 ft returns the
            look angle (the shot is not aimed: the zero cannot be measured that close); a target closer than
            about `2 * max(|sight height * cos(cant)|, calc step)` is solved geometrically (straight line, no
            gravity or drag); a negative distance is not supported (aim backwards with the look angle) and raises
            `ZeroFindingError`.  Cant is part of the shot: the sight height is rotated by it, the solver keeps
            the shot's barrel azimuth, and the returned angle is the barrel elevation for that shot, which hits
            the line of sight at the target.  A lofted search whose only sign change is a jump of the miss (a shot
            near the vertical that falls short or carries past the target), not a zero, raises `ZeroFindingError`.

        Returns:
            Barrel elevation needed to hit the zero point.
        """
        ...

    def find_zero_point(
        self, shot_info: Shot, distance: Distance, lofted: bool = False
    ) -> tuple[Angular, TrajectoryData]:
        """Calculate the lower or lofted zero and return its angle and terminal point.

        The returned point is the terminal ``RANGE`` point evaluated by the
        successful zero-finding iteration; implementations must not perform a
        separate final trajectory integration to obtain it.

        Args:
            shot_info: Complete shot configuration used for the zero solve.
            distance: Slant distance from the sight to the requested zero point.
            lofted: If True, select the higher trajectory that reaches the
                zero point; otherwise select the lower trajectory.

        Note:
            For a distance shorter than 0.01 ft and for a close target (see `find_zero_angle`) no trajectory is
            evaluated, so `SolverRuntimeError` is raised instead of returning a point.

        Returns:
            A pair of the selected barrel elevation and the corresponding
            terminal trajectory point.

        Raises:
            SolverRuntimeError: If a zero-angle fast path did not evaluate a
                trajectory point.
        """
        ...

    def find_apex(self, shot_info: Shot) -> TrajectoryData:
        """Find the apex of the trajectory: the point where the vertical velocity goes from positive to negative.

        Args:
            shot_info: Complete shot configuration used for the integration.

        Returns:
            The trajectory data at the apex.

        Raises:
            SolverRuntimeError: If no apex is found in the trajectory.
            ValueError: If the barrel elevation is not greater than 0.
        """
        ...

    def find_max_range(
        self, shot_info: Shot, angle_bracket_deg: tuple[float, float] = (0, 90)
    ) -> tuple[Distance, Angular]:
        """Find the maximum range along the look angle of the shot, and the launch angle that reaches it.

        Args:
            shot_info: Complete shot configuration (gun, ammo, environment, look angle).
            angle_bracket_deg: Bracket `(low, high)` in degrees of the launch angles to search.  Both bounds must be
                finite.  A reversed bracket (`low > high`) is not searched: the range is that of the launch angle in the
                middle of the bracket.

        Returns:
            A pair of the maximum slant range and the launch angle to reach it.  If no launch angle of the
            bracket crosses the line of sight (the bracket lies below the look angle, it is degenerate, or the shot
            starts below the minimum altitude), the range is 0 ft and the angle is meaningless.

        Raises:
            SolverRuntimeError: If a bound of the bracket is NaN or infinite.
        """
        ...

    def integrate_raw_at(self, shot_info: Shot, key_attribute: str, target_value: float) -> tuple[Any, TrajectoryData]:
        """Integrate until a raw key reaches a target value and return the point where it does.

        Args:
            shot_info: Complete shot configuration used for the integration.
            key_attribute: The raw field to track: 'time', 'mach', 'position.x', 'position.y', 'position.z',
                'velocity.x', 'velocity.y' or 'velocity.z' (raw units: seconds, feet, feet per second; `mach` is
                the speed of sound at the point, not a Mach number).
            target_value: The value the key must reach.

        Returns:
            A pair of the raw point (a `BaseTrajData`, or an engine-specific equivalent such as
            `CythonizedBaseTrajData`) and the same point as `TrajectoryData`.

        Raises:
            AttributeError: If `key_attribute` is not one of the keys above.
            InterceptionError: If the integration ends before the key reaches the value; `last_data` holds the
                last integrated point as a (raw point, `TrajectoryData`) pair.
        """
        ...


# Type variable for engine configuration
ConfigT = TypeVar("ConfigT", contravariant=True)  # noqa: PLC0105 -- public name, re-exported from generics/__init__.py


@runtime_checkable
class EngineFactoryProtocol(Protocol[ConfigT]):
    def __call__(self, config: ConfigT | None) -> EngineProtocol:
        """Make any Engine constructor or factory to match this signature"""
        ...
