import pytest
import shapely as sh

from kelvinscope.dc.model import DCError
from kelvinscope.dc.triangles import triangulate


def test_mesh_limit_reports_requested_and_available_nodes():
    with pytest.raises(DCError) as error:
        triangulate(sh.box(0, 0, 10, 10), [], 1, limit=50)
    assert error.value.code == "MESH_LIMIT"
    assert error.value.detail["requested_nodes"] == 140
    assert error.value.detail["available_nodes"] == 50
    assert error.value.detail["refinement"] == "interior"
