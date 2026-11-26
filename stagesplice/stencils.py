"""Compatibility surface for the translated-matte stencil workflow."""

from .cropwork import stencil_difference
from .representatives import (append_span, apply_representative, apply_swap,
                              choose_plan, compare_crops, evaluate_swap,
                              plan_representatives, place_at_origin,
                              select_representatives)

compare_translated_matte_stencils = stencil_difference
plan_stencils = plan_representatives

__all__ = [
    "stencil_difference", "compare_translated_matte_stencils",
    "plan_representatives", "plan_stencils", "compare_crops",
    "select_representatives", "choose_plan", "evaluate_swap", "apply_swap",
    "apply_representative", "append_span", "place_at_origin",
]
