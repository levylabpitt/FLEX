from pathlib import Path

from .dualmask import (
    MAX_LEVEL,
    N_PIXELS,
    PhaseCalibration,
    PixelMap,
    StripeCalibration,
    field_to_masks,
    masks_to_field,
    shape_to_levels,
)
from .jenoptik import JenoptikSLM, SLMError

# Project-level folder holding the measured calibrations (pixelmap.json, phase_LO.npz, ...)
CAL_DIR = Path(__file__).resolve().parents[3] / "calibration"

__all__ = [
    "CAL_DIR", "MAX_LEVEL", "N_PIXELS", "PhaseCalibration", "PixelMap", "StripeCalibration",
    "field_to_masks", "masks_to_field", "shape_to_levels",
    "JenoptikSLM", "SLMError",
]
