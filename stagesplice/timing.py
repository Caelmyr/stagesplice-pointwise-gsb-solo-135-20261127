"""Compatibility spelling for hold timing / GIF centisecond scheduling."""
from .holds import *  # noqa: F401,F403
from .holds import (  # noqa: F401
    HoldInfeasible, build_hold_plan, plan_from_raw, hold_plan_tool,
    schedule_gif, schedule_from_raw,
    plan_holds, quantize_durations,
)
