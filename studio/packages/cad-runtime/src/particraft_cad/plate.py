from dataclasses import asdict, dataclass
import math

from .errors import CadError

MODEL_TYPE = "rectangular_through_hole_plate"
FACE_IDS = frozenset({"left", "right", "front", "back", "bottom", "top", "hole"})


def finite_number(value: object, name: str) -> float:
    if type(value) in (int, float):
        try:
            result = float(value)
        except OverflowError:
            pass
        else:
            if math.isfinite(result):
                return result
    raise CadError("invalid_parameter", f"{name} must be a finite number.")


@dataclass(frozen=True)
class Plate:
    width_mm: float
    depth_mm: float
    thickness_mm: float
    hole_radius_mm: float

    @classmethod
    def from_parameters(cls, parameters: dict) -> "Plate":
        plate = cls(**{
            name: finite_number(parameters.get(name), name)
            for name in cls.__dataclass_fields__
        })
        if min(plate.width_mm, plate.depth_mm, plate.thickness_mm, plate.hole_radius_mm) <= 0:
            raise CadError("invalid_parameter", "Plate dimensions and hole radius must be positive.")
        if plate.hole_radius_mm >= min(plate.width_mm, plate.depth_mm) / 2:
            raise CadError("invalid_parameter", "The through hole must fit inside the plate.")
        return plate

    def move_top(self, distance_mm: float) -> "Plate":
        thickness = self.thickness_mm + distance_mm
        if thickness == self.thickness_mm:
            raise CadError("invalid_parameter", "The displacement must change the plate thickness.")
        return self.from_parameters({**asdict(self), "thickness_mm": thickness})
