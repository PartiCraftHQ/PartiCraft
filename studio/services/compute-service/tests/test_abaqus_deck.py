import json
import base64
import tempfile
from pathlib import Path

import pytest

from tianix_abaqus import AbaqusAdapter
from tianix_fem import AbaqusDeckError, prepare_abaqus_deck, render_deck


HEX_DECK = """*HEADING
** A user comment and a keyword that the typed compatibility model does not know.
*AMPLITUDE, NAME=RAMP
0., 0., 1., 1.
*NODE
1, 0, 0, 0
2, 1, 0, 0
3, 1, 1, 0
4, 0, 1, 0
5, 0, 0, 1
6, 1, 0, 1
7, 1, 1, 1
8, 0, 1, 1
*ELEMENT, TYPE=C3D8, ELSET=BODY
1, 1, 2, 3, 4, 5, 6, 7, 8
*MATERIAL, NAME=STEEL
*ELASTIC
210000000000., 0.3
*SOLID SECTION, ELSET=BODY, MATERIAL=STEEL
,
*STEP, NAME=LOAD, NLGEOM=YES
*STATIC
0.1, 1.0
*BOUNDARY
1, 1, 3
*END STEP
"""


def test_abaqus_open_deck_capability_is_not_limited_by_typed_profile():
    open_profile = AbaqusAdapter.capabilities["profile_capabilities"]["abaqus-deck/v1"]
    assert open_profile["supports_all_manual_keywords"] is True
    assert open_profile["typed_limits_apply"] is False
    assert AbaqusAdapter.capabilities["preprocessing"]["default_agent_tool"] == "create_abaqus_input"


def test_open_deck_preserves_unknown_keywords_and_extracts_preview_mesh():
    prepared = prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": HEX_DECK})
    assert "*AMPLITUDE, NAME=RAMP" in prepared["deck_text"]
    assert prepared["deck_summary"]["keywords"][:3] == ["HEADING", "AMPLITUDE", "NODE"]
    assert prepared["deck_summary"]["node_count"] == 8
    assert prepared["deck_summary"]["element_count"] == 1
    assert prepared["cell_type"] == "hex8"
    assert len(prepared["geometry"]["mesh_faces"]) == 6


def test_open_deck_reports_recursive_include_closure():
    prepared = prepare_abaqus_deck({
        "schema_version": "abaqus-deck/v1",
        "deck": "*HEADING\n*INCLUDE, INPUT=parts\\mesh.inc\n",
        "assets": [
            {"path": "parts/mesh.inc", "content": "*INCLUDE, INPUT=nodes.inc\n"},
            {"path": "parts/nodes.inc", "content": "*NODE\n1,0,0,0\n"},
        ],
    })
    assert prepared["deck_summary"]["include_dependencies"] == [
        {"source": "<model.inp>", "path": "parts/mesh.inc"},
        {"source": "parts/mesh.inc", "path": "parts/nodes.inc"},
    ]


def test_open_deck_rejects_missing_include_asset():
    with pytest.raises(AbaqusDeckError, match="\\*INCLUDE 资产不完整"):
        prepare_abaqus_deck({
            "schema_version": "abaqus-deck/v1",
            "deck": "*HEADING\n*INCLUDE, INPUT=missing.inc\n",
        })


def test_open_deck_checks_external_include_assets(tmp_path):
    nested = tmp_path / "nodes.inc"
    nested.write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    prepared = prepare_abaqus_deck({
        "schema_version": "abaqus-deck/v1",
        "deck": "*HEADING\n*INCLUDE, INPUT=parts/mesh.inc\n",
        "_asset_files": [("parts/mesh.inc", nested)],
    })
    assert prepared["deck_summary"]["include_dependencies"] == [
        {"source": "<model.inp>", "path": "parts/mesh.inc"},
    ]


def test_open_deck_keeps_advanced_keyword_families_opaque_to_the_preview():
    deck = """*HEADING
advanced input
*USER ELEMENT, NODES=8, TYPE=U1, PROPERTIES=3
1, 2, 3
*UEL PROPERTY
10., 20., 30.
*CONTACT
*CONTACT INCLUSIONS
PAIR_A, PAIR_B
*STEP, NAME=COUPLED
*COUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE
*HEAT TRANSFER
0.1, 1.0
*END STEP
"""
    prepared = prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": deck})
    assert prepared["deck_text"] == deck
    assert "USER ELEMENT" in prepared["deck_summary"]["keywords"]
    assert "CONTACT INCLUSIONS" in prepared["deck_summary"]["keywords"]
    assert prepared["deck_summary"]["preview_supported"] is False


def test_blocks_are_an_explicit_alternative_to_raw_deck_text():
    text = render_deck({
        "schema_version": "abaqus-deck/v1",
        "deck": {"blocks": [
            {"keyword": "HEADING", "data": ["generated"]},
            {"keyword": "STEP", "options": {"NAME": "one"}},
            {"keyword": "STATIC", "data": [[0.1, 1.0]]},
            {"keyword": "END STEP"},
        ]},
    })
    assert "*HEADING\ngenerated" in text
    assert "*STEP,NAME=one" in text
    assert "0.1, 1" in text


def test_incomplete_step_is_rejected_before_a_solver_worker_is_used():
    with pytest.raises(AbaqusDeckError, match="分析步不完整"):
        render_deck({"schema_version": "abaqus-deck/v1", "deck": "*HEADING\n*STEP\n*STATIC\n"})


def test_shell_deck_is_previewed_without_filtering_or_rejecting_input():
    deck = "*HEADING\n*NODE\n1,0,0,0\n2,1,0,0\n3,0,1,0\n*SHELL SECTION\n1.0\n*ELEMENT,TYPE=S4\n1,1,2,3,1\n"
    prepared = prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": deck})
    assert prepared["deck_text"] == deck
    assert prepared["deck_summary"]["preview_supported"] is True
    assert len(prepared["geometry"]["mesh_faces"]) == 1


def test_mixed_solid_shell_mesh_keeps_source_element_count_when_preview_is_partial():
    deck = """*HEADING
mixed mesh
*NODE
1,0,0,0
2,1,0,0
3,1,1,0
4,0,1,0
5,0,0,1
6,1,0,1
7,1,1,1
8,0,1,1
9,2,0,0
10,2,1,0
*ELEMENT, TYPE=C3D8, ELSET=SOLID
1,1,2,3,4,5,6,7,8
*ELEMENT, TYPE=S4, ELSET=SHELL
2,2,9,10,3
*STEP
*STATIC
0.1,1.0
*END STEP
"""
    prepared = prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": deck})
    assert prepared["deck_summary"]["element_count"] == 2
    assert prepared["deck_summary"]["preview_element_count"] == 0
    assert prepared["deck_summary"]["element_types"] == ["C3D8", "S4"]
    assert prepared["deck_summary"]["preview_supported"] is True
    assert len(prepared["geometry"]["mesh_faces"]) == 7
    assert prepared["geometry"]["mesh_edges"] == []
    assert prepared["deck_text"] == deck


def test_beam_mesh_is_previewed_as_centerline_edges():
    deck = """*HEADING
beam preview
*NODE
1,0,0,0
2,1,0,0
3,2,0,0
*ELEMENT, TYPE=B32, ELSET=BEAM
1,1,2,3
*BEAM SECTION, SECTION=RECT, ELSET=BEAM, MATERIAL=STEEL
0.01, 0.01
*MATERIAL, NAME=STEEL
*ELASTIC
1.0E9, 0.3
*STEP
*STATIC
0.1,1.0
*END STEP
"""
    prepared = prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": deck})
    assert prepared["deck_summary"]["element_count"] == 1
    assert prepared["deck_summary"]["element_types"] == ["B32"]
    assert prepared["deck_summary"]["preview_edge_count"] == 2
    assert prepared["deck_summary"]["preview_supported"] is True
    assert prepared["geometry"]["mesh_edges"] == [[0, 1], [1, 2]]


def test_adapter_writes_the_original_deck_and_keeps_metadata_small():
    with tempfile.TemporaryDirectory() as raw:
        directory = Path(raw)
        prepared = AbaqusAdapter().prepare({"schema_version": "abaqus-deck/v1", "title": "开放输入", "deck": HEX_DECK,
                                            "assets": [{"path": "tables/load.inc", "content": "1., 2.\n"}]}, directory)
        assert (directory / "model.inp").read_text(encoding="utf8") == HEX_DECK
        assert (directory / "tables" / "load.inc").read_text(encoding="utf8") == "1., 2.\n"
        persisted = json.loads((directory / "prepared.json").read_text(encoding="utf8"))
        assert persisted["profile"] == "abaqus-deck/v1"
        assert "deck_text" not in persisted
        assert "deck" not in persisted["parameters"]
        assert "assets" not in persisted["parameters"]
        assert prepared["deck_summary"]["sha256"]


def test_adapter_passes_owned_user_subroutine_to_abaqus():
    with tempfile.TemporaryDirectory() as raw:
        directory = Path(raw)
        source = {"schema_version": "abaqus-deck/v1", "deck": HEX_DECK,
                  "user_subroutine": "umat.for",
                  "assets": [{"path": "umat.for", "content": "      subroutine umat\n"}]}
        AbaqusAdapter().prepare(source, directory)
        command = AbaqusAdapter._command(type("Installation", (), {"executable": "abq2022.bat"})(), directory, "datacheck")
        assert command[:4] == ["abq2022.bat", "job=model", "input=model.inp", "datacheck"]
        assert command[-1] == "user=umat.for"


def test_binary_auxiliary_assets_round_trip_without_utf8_decoding():
    payload = {"schema_version": "abaqus-deck/v1", "deck": HEX_DECK,
               "assets": [{"path": "tables/raw.bin", "content_base64": base64.b64encode(b"\x00\xff\x10").decode("ascii")}]}
    with tempfile.TemporaryDirectory() as raw:
        directory = Path(raw)
        AbaqusAdapter().prepare(payload, directory)
        assert (directory / "tables" / "raw.bin").read_bytes() == b"\x00\xff\x10"


def test_asset_requires_exactly_one_text_or_base64_payload():
    with pytest.raises(AbaqusDeckError, match="只能提供"):
        prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": HEX_DECK,
                             "assets": [{"path": "a.inc", "content": "x", "content_base64": "eA=="}]})
    with pytest.raises(AbaqusDeckError, match="只能提供"):
        prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": HEX_DECK,
                             "assets": [{"path": "a.inc"}]})


def test_user_subroutine_must_be_an_owned_asset():
    source = {"schema_version": "abaqus-deck/v1", "deck": HEX_DECK,
              "user_subroutine": "subroutines/umat.for",
              "assets": [{"path": "subroutines/umat.for", "content": "      subroutine umat\n"}]}
    prepared = prepare_abaqus_deck(source)
    assert prepared["assets"][0][0] == "subroutines/umat.for"
    with pytest.raises(AbaqusDeckError, match="必须同时作为 Abaqus asset"):
        prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": HEX_DECK,
                             "user_subroutine": "umat.for"})


def test_successful_open_deck_solve_survives_viewer_exporter_gap(tmp_path):
    adapter = AbaqusAdapter()
    directory = Path(tmp_path)
    adapter.prepare({"schema_version": "abaqus-deck/v1", "deck": HEX_DECK}, directory)
    calls = []

    def run(argv, work, log, timeout):
        calls.append(argv)
        if len(argv) > 1 and argv[1] != "python":
            (work / "model.odb").write_bytes(b"native odb")
            (work / "model.sta").write_text("THE ANALYSIS HAS COMPLETED SUCCESSFULLY", encoding="ascii")
            return
        raise RuntimeError("viewer exporter does not understand this ODB")

    result = adapter.execute(
        type("Installation", (), {"executable": "abq2022.bat"})(),
        directory,
        run,
        lambda _: None,
    )
    assert result["raw_results_only"] is True
    assert result["fields"] == []
    assert (directory / "model.odb").read_bytes() == b"native odb"
    assert len(calls) == 2


def test_asset_path_cannot_escape_the_validation_directory():
    with pytest.raises(AbaqusDeckError, match="相对路径"):
        prepare_abaqus_deck({"schema_version": "abaqus-deck/v1", "deck": "*HEADING\n",
                             "assets": [{"path": "../outside.inc", "content": "bad"}]})
