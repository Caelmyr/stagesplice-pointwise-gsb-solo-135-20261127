"""Alias module for the source exposure / crease-repair vocabulary."""
from __future__ import annotations

from .color import color_copy, crease_job, exposure_preview
from .lightingplan import parse_crease, repair_crease_array
from .lighting import crease_repair, repair_crease

crease_repair_preview = exposure_preview
repair_clipped_crease = repair_crease_array
backup_crease_fill = repair_crease_array

__all__ = [
    "color_copy", "crease_job", "exposure_preview", "parse_crease",
    "repair_crease_array", "repair_crease", "crease_repair",
    "crease_repair_preview", "repair_clipped_crease", "backup_crease_fill",
]
