"""Read public visualization data from immutable solver output; never invent fields."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np


FIELD_SOURCES = {
    "pressure": ("pressure", "压力", "Pa", None),
    "velocity_magnitude": ("v", "速度大小", "m/s", None),
    "velocity_x": ("v", "速度 X", "m/s", 0),
    "velocity_y": ("v", "速度 Y", "m/s", 1),
    "velocity_z": ("v", "速度 Z", "m/s", 2),
    "displacement_magnitude": ("displacement", "位移大小", "m", None),
    "displacement_x": ("displacement", "位移 X", "m", 0),
    "displacement_y": ("displacement", "位移 Y", "m", 1),
    "displacement_z": ("displacement", "位移 Z", "m", 2),
}


@dataclass(frozen=True)
class FrameSource:
    path: Path
    prefix: str = ""

    @property
    def phase(self) -> str:
        return self.prefix.rstrip("_") or self.path.stem.split("_", 1)[0]


def source_ref(value: Path | FrameSource) -> FrameSource:
    return value if isinstance(value, FrameSource) else FrameSource(value)


def source_signature(value: Path | FrameSource) -> tuple:
    source = source_ref(value)
    stat = source.path.stat()
    return (str(source.path), stat.st_size, stat.st_mtime_ns, source.prefix)


def frame_catalog(paths: list[Path]) -> dict:
    signature = tuple(source_signature(path) for path in paths)
    return _catalog(signature)


@lru_cache(maxsize=32)
def _catalog(signature: tuple) -> dict:
    available = set(FIELD_SOURCES)
    frames = []
    for index, (filename, _, _, prefix) in enumerate(signature):
        with np.load(filename, allow_pickle=False) as data:
            available &= {
                key
                for key, (source, _, _, component) in FIELD_SOURCES.items()
                if prefix + source in data.files
                and (
                    component is None
                    or (np.asarray(data[prefix + source]).ndim == 2
                        and np.asarray(data[prefix + source]).shape[1] > component)
                )
            }
            time = (
                float(np.asarray(data["time"]).reshape(()))
                if "time" in data.files
                else None
            )
            if time is not None and not np.isfinite(time):
                raise ValueError("结果时间含有无效数值")
            frames.append(
                {
                    "frame_index": index,
                    "filename": Path(filename).name,
                    "time": time,
                    "time_unit": "s",
                }
            )
    return {
        "frames": frames,
        "fields": [
            {"key": key, "label": label, "unit": unit}
            for key, (_, label, unit, _) in FIELD_SOURCES.items()
            if key in available and frames
        ],
    }


def read_frame(path: Path | FrameSource, limit: int = 10000) -> dict:
    from .pointcloud import read_preview

    ref = source_ref(path)
    result = read_preview(
        ref.path,
        ref.prefix,
        fields={key: (spec[0], spec[3]) for key, spec in FIELD_SOURCES.items()},
        limit=limit,
    )
    return {
        "time": result["time"],
        "time_unit": "s",
        "total_points": result["total_points"],
        "bounding_box": result["bounding_box"],
        "field_ranges": result["ranges"],
        "points": [
            {
                "particle_id": int(source_id),
                "position": result["positions"][i].tolist(),
                **{key: float(values[i]) for key, values in result["fields"].items()},
            }
            for i, source_id in enumerate(result["ids"])
        ],
    }


def grouped_catalog(groups: list[list[Path]]) -> dict:
    signature = tuple(
        tuple(source_signature(path) for path in group) for group in groups
    )
    return _grouped_catalog(signature)


@lru_cache(maxsize=32)
def _grouped_catalog(signature: tuple) -> dict:
    catalogs = [_catalog(group) for group in signature]
    fields = set(FIELD_SOURCES)
    frames = []
    for index, catalog in enumerate(catalogs):
        fields &= {field["key"] for field in catalog["fields"]}
        times = [frame["time"] for frame in catalog["frames"]]
        if len(set(times)) > 1:
            raise ValueError("不同材料的帧时间不一致，不能合并显示")
        frames.append(
            {
                "frame_index": index,
                "filename": catalog["frames"][0]["filename"],
                "time": times[0],
                "time_unit": "s",
            }
        )
    return {
        "frames": frames,
        "fields": [
            {"key": key, "label": label, "unit": unit}
            for key, (_, label, unit, _) in FIELD_SOURCES.items()
            if key in fields and frames
        ],
    }


def read_group(paths: list[Path], limit: int = 10000) -> dict:
    frames = [read_frame(path, 0 if limit == 0 else max(1, limit // len(paths))) for path in paths]
    if len({frame["time"] for frame in frames}) > 1:
        raise ValueError("不同材料的帧时间不一致，不能合并显示")
    points = []
    total = 0
    bounds = []
    for path, frame in zip(paths, frames):
        points.extend(
            {
                **point,
                "particle_id": point["particle_id"] + total,
                "phase": source_ref(path).phase,
            }
            for point in frame["points"]
        )
        total += frame["total_points"]
        if frame["bounding_box"]:
            bounds.extend(frame["bounding_box"])
    return {
        "points": points,
        "total_points": total,
        "time": frames[0]["time"],
        "time_unit": "s",
        "bounding_box": [
            np.min(bounds, axis=0).tolist(),
            np.max(bounds, axis=0).tolist(),
        ]
        if bounds
        else None,
    }
