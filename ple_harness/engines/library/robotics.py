"""Robotics and motion formulas."""
import math

from ..core import need
from ._spec import A, P, Z, formula

D = "robotics"


def _ik(l1, l2, x, y):
    c2 = (x * x + y * y - l1 * l1 - l2 * l2) / (2 * l1 * l2)
    need(-1 - 1e-9 <= c2 <= 1 + 1e-9, "target is out of reach")
    t2 = math.acos(max(-1.0, min(1.0, c2)))
    t1 = math.atan2(y, x) - math.atan2(l2 * math.sin(t2), l1 + l2 * math.cos(t2))
    return math.degrees(t1), {"theta2_deg": math.degrees(t2)}


formula("two_link_ik", D, "Inverse kinematics of a planar two-link arm", "cos t2 = (r^2 - l1^2 - l2^2)/(2 l1 l2)",
        [P("l1", "length", "link 1"), P("l2", "length", "link 2"), A("x", "length", "target x"), A("y", "length", "target y")],
        "deg (joint 1, elbow-positive solution)", "Planar kinematics", "inverse kinematics, robot arm", _ik,
        ("unit links to (1, 1)", {"l1": 1, "l2": 1, "x": 1, "y": 1}, 0.0, "elbow at 90 deg"))


def _trap(distance, v_max, a_max):
    if v_max * v_max / a_max >= distance:
        t = 2 * math.sqrt(distance / a_max)
        return t, {"profile": "triangular", "peak_velocity": a_max * t / 2}
    return distance / v_max + v_max / a_max, {"profile": "trapezoidal", "peak_velocity": v_max}


formula("trapezoidal_motion", D, "Move time with a trapezoidal velocity profile", "t = d/v + v/a, or 2 sqrt(d/a)",
        [P("distance", "m", "travel"), P("v_max", "m/s", "speed limit"), P("a_max", "m/s2", "acceleration limit")], "s",
        "Kinematics", "motion profile, trajectory, move time", _trap,
        ("1 m at 0.5 m/s, 1 m/s2", {"distance": 1, "v_max": 0.5, "a_max": 1}, 2.5, "2 + 0.5"))
formula("motor_gear_torque", D, "Motor torque through a gear reduction",
        "Tm = T_load/(N eff) + (Jm + J_load/N^2) alpha N",
        [Z("t_load", "N m", "load torque"), P("ratio", "-", "reduction"), P("eff", "-", "gear efficiency"),
         Z("j_motor", "kg m2", "rotor inertia"), Z("j_load", "kg m2", "load inertia"), Z("alpha_load", "rad/s2", "load acceleration")],
        "N m", "Reflected inertia", "gear motor, actuator sizing, reflected inertia",
        lambda t_load, ratio, eff, j_motor, j_load, alpha_load: t_load / (ratio * eff) + (j_motor + j_load / ratio ** 2) * alpha_load * ratio,
        ("10 N m through 10:1", {"t_load": 10, "ratio": 10, "eff": 0.8, "j_motor": 0.001, "j_load": 0.1, "alpha_load": 5},
         1.35, "1.25 + 0.002 x 50"))
