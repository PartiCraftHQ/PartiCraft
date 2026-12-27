import numpy as np
import pytest

from particraft_preprocessing import generate_discretization
from particraft_preprocessing.export import export_vtk


def test_vtk_exports_full_arrays_and_preserves_variable_axes(tmp_path):
    pytest.importorskip("vtkmodules")
    from vtkmodules.vtkIOXML import vtkXMLRectilinearGridReader, vtkXMLPolyDataReader
    from vtkmodules.util.numpy_support import vtk_to_numpy
    folder = tmp_path / 'data'
    generate_discretization(folder, dict(x=[0, .2, 1], y=[0, .5], z=[0, 1]),
                            lambda p: np.ones(len(p), dtype=bool), source={}, preview_points=1)
    result = export_vtk(folder / 'manifest.json')
    grid = vtkXMLRectilinearGridReader()
    grid.SetFileName(result['grid'])
    grid.Update()
    np.testing.assert_array_equal(vtk_to_numpy(grid.GetOutput().GetXCoordinates()), [0, .2, 1])
    assert grid.GetOutput().GetNumberOfCells() == 2
    cloud = vtkXMLPolyDataReader()
    cloud.SetFileName(result['particles'])
    cloud.Update()
    assert cloud.GetOutput().GetNumberOfPoints() == 16
    assert cloud.GetOutput().GetNumberOfVerts() == 16
    np.testing.assert_array_equal(vtk_to_numpy(cloud.GetOutput().GetPointData().GetArray('cell_ids')),
                                  np.load(folder / 'cell_ids.npy'))


def test_vtk_grid_only_has_no_particle_export(tmp_path):
    pytest.importorskip("vtkmodules")
    folder = tmp_path / 'data'
    generate_discretization(folder, dict(x=[0, 1], y=[0, 1], z=[0, 1]),
                            source={}, particles_per_axis=None)
    assert export_vtk(folder / 'manifest.json')['particles'] is None
