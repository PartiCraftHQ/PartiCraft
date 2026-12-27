"""Optional standard VTK exports; VTK is imported only inside this function."""
from __future__ import annotations

import json
from pathlib import Path
import numpy as np

from .generate import SCHEMA_VERSION


def export_vtk(manifest_path, output_dir=None) -> dict:
    """Export a full background grid as VTR and optional full particles as VTP.

    Intended for the product Python with VTK installed, never imported by the
    geometry worker. VTR retains the exact rectilinear coordinate arrays. Preview
    sampling is not used for these exports. Original datasets are not modified.
    """
    from vtkmodules.util.numpy_support import numpy_to_vtk
    from vtkmodules.vtkCommonCore import VTK_DOUBLE
    from vtkmodules.vtkCommonDataModel import vtkRectilinearGrid, vtkPolyData, vtkCellArray
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkIOXML import vtkXMLRectilinearGridWriter, vtkXMLPolyDataWriter

    manifest_path = Path(manifest_path).resolve()
    directory = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("units") != "m":
        raise ValueError("Unsupported discretization manifest or units")
    output = Path(output_dir).resolve() if output_dir is not None else directory / "exports"
    output.mkdir(parents=True, exist_ok=True)
    grid_path, particle_path = output / "grid.vtr", output / "particles.vtp"
    if grid_path.exists() or (manifest.get("particles") is not None and particle_path.exists()):
        raise FileExistsError("Export files already exist; choose a separate output version")
    grid = vtkRectilinearGrid()
    axes = [np.load(directory / manifest["grid"]["axes"][name], allow_pickle=False) for name in "xyz"]
    grid.SetDimensions(*(len(a) for a in axes))
    for setter, values in zip((grid.SetXCoordinates, grid.SetYCoordinates, grid.SetZCoordinates), axes):
        setter(numpy_to_vtk(values, deep=True, array_type=VTK_DOUBLE))
    writer = vtkXMLRectilinearGridWriter()
    writer.SetFileName(str(grid_path))
    writer.SetInputData(grid)
    if writer.Write() != 1:
        raise OSError("VTK grid export failed")
    result = dict(grid=str(grid_path), particles=None)
    particles = manifest.get("particles")
    if particles is not None:
        positions = np.load(directory / particles["positions"], mmap_mode="r", allow_pickle=False)
        point_array = numpy_to_vtk(np.asarray(positions), deep=False, array_type=VTK_DOUBLE)
        points = vtkPoints()
        points.SetData(point_array)
        cloud = vtkPolyData()
        cloud.SetPoints(points)
        # Fixed-size vertex cells avoid one Python insert per particle.
        connectivity = np.arange(len(positions), dtype=np.int64)
        vertices = vtkCellArray()
        vertices.SetData(1, numpy_to_vtk(connectivity, deep=False))
        cloud.SetVerts(vertices)
        held_arrays = []
        for field in ("volumes", "sizes", "cell_ids"):
            values = np.load(directory / particles[field], mmap_mode="r", allow_pickle=False)
            held_arrays.append(values)
            data = numpy_to_vtk(np.asarray(values), deep=False)
            data.SetName(field)
            cloud.GetPointData().AddArray(data)
        writer = vtkXMLPolyDataWriter()
        writer.SetFileName(str(particle_path))
        writer.SetInputData(cloud)
        if writer.Write() != 1:
            raise OSError("VTK particle export failed")
        result["particles"] = str(particle_path)
    return result
