"""Public aliases for the pair-lighting table and crease repair workflow.

The implementation lives in :mod:`stagesplice.lightingplan`; this module keeps
the vocabulary from the workbench labels available as direct Python imports.
"""
from __future__ import annotations

from .lightingplan import (build_lighting_plans, lighting_table, measure_pair_arrays,
                           parse_crease, repair_crease_array)

# Descriptive aliases used by different parts of the studio vocabulary.
pair_lighting_patches = lighting_table
lighting_patch_table = lighting_table
patch_lighting_plan = lighting_table
lighting_plan = lighting_table
patch_plan = lighting_table
compare_lighting_tables = lighting_table
crease_repair = repair_crease_array
repair_crease = repair_crease_array
fit_lighting_tiers = build_lighting_plans
measure_lighting_patch = measure_pair_arrays

__all__ = [
    "build_lighting_plans", "lighting_table", "pair_lighting_patches",
    "lighting_patch_table", "patch_lighting_plan", "lighting_plan", "patch_plan",
    "compare_lighting_tables", "measure_pair_arrays", "measure_lighting_patch",
    "parse_crease", "repair_crease_array", "crease_repair", "repair_crease",
    "fit_lighting_tiers",
]
