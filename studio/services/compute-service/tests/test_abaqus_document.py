import pytest

from tianix_fem import AbaqusDeckError, document_diff, document_summary, edit_document, parse_document


SOURCE = """** user header
*HEADING
complex model
*MATERIAL, NAME=STEEL
*ELASTIC
210000., 0.3
*STEP, NAME=LOAD
*STATIC
0.1, 1.0
*OUTPUT, FIELD
*NODE OUTPUT
U
*END STEP
"""


def test_document_parser_preserves_order_and_reports_occurrences():
    document = parse_document(SOURCE)
    assert document.render() == SOURCE
    summary = document_summary(document)
    assert summary["block_count"] == 8
    assert summary["blocks"][1]["keyword"] == "MATERIAL"
    assert summary["blocks"][1]["occurrence"] == 0
    assert summary["blocks"][-1]["keyword"] == "END STEP"


def test_document_summary_adds_context_and_keyword_family_without_filtering_blocks():
    document = parse_document("""*PART, NAME=BODY
*NODE
1,0,0,0
*END PART
*MATERIAL, NAME=STEEL
*ELASTIC
1., 0.3
*STEP, NAME=LOAD
*STATIC
0.1, 1.0
*OUTPUT, FIELD
*NODE OUTPUT
U
*END STEP
""")
    summary = document_summary(document)
    node = next(item for item in summary["blocks"] if item["keyword"] == "NODE")
    elastic = next(item for item in summary["blocks"] if item["keyword"] == "ELASTIC")
    output = next(item for item in summary["blocks"] if item["keyword"] == "OUTPUT")
    assert node["context"] == "part:BODY"
    assert node["family"] == "mesh_and_regions"
    assert elastic["context"] == "material:STEEL"
    assert elastic["family"] == "material"
    assert output["context"] == "step:LOAD"
    assert output["family"] == "output"


def test_document_summary_extracts_assembly_sets_surfaces_materials_and_contacts():
    document = parse_document("""*PART, NAME=BODY
*NODE
1,0,0,0
*NSET, NSET=FIXED
1
*ELSET, ELSET=SOLID
1
*SURFACE, NAME=TOP, TYPE=ELEMENT
SOLID, S2
*END PART
*ASSEMBLY, NAME=ROOT
*INSTANCE, NAME=BODY-1, PART=BODY
*END INSTANCE
*END ASSEMBLY
*MATERIAL, NAME=STEEL
*ELASTIC
1., 0.3
*STEP, NAME=LOAD
*CONTACT PAIR, INTERACTION=HARD
TOP, TOP
*END STEP
""")
    semantic = document_summary(document)["semantic"]
    assert semantic["parts"][0]["name"] == "BODY"
    assert semantic["instances"][0]["part"] == "BODY"
    assert {item["name"] for item in semantic["sets"]} == {"FIXED", "SOLID"}
    assert semantic["surfaces"][0]["surface_type"] == "ELEMENT"
    assert semantic["materials"][0]["name"] == "STEEL"
    assert semantic["contacts"][0]["interaction"] == "HARD"


def test_document_summary_exposes_include_dependencies_without_parsing_their_contents():
    document = parse_document("*HEADING\ninclude graph\n*INCLUDE, INPUT=parts\\mesh.inc\n")
    summary = document_summary(document)
    assert summary["includes"] == [{"index": 1, "path": "parts\\mesh.inc", "start_line": 3}]


def test_document_edit_replaces_one_block_and_keeps_unknown_blocks():
    document = parse_document(SOURCE)
    edited = edit_document(document, [
        {"action": "replace", "keyword": "STATIC", "text": "*STATIC\n0.01, 2.0"},
        {"action": "insert_after", "keyword": "MATERIAL", "text": "*DENSITY\n7800."},
    ])
    text = edited.render()
    assert "*STATIC\n0.01, 2.0" in text
    assert "*DENSITY\n7800." in text
    assert "*OUTPUT, FIELD" in text
    assert "** user header" in text


def test_document_edit_does_not_accept_ambiguous_or_unknown_actions():
    document = parse_document(SOURCE)
    with pytest.raises(AbaqusDeckError, match="没有找到"):
        edit_document(document, [{"action": "remove", "keyword": "CONTACT"}])
    with pytest.raises(AbaqusDeckError, match="不支持"):
        edit_document(document, [{"action": "rewrite", "keyword": "STATIC", "text": "*STATIC"}])


def test_document_diff_reports_local_keyword_change_and_stable_hashes():
    before = parse_document(SOURCE)
    after = edit_document(before, [
        {"action": "replace", "keyword": "STATIC", "text": "*STATIC\n0.02, 2.0"},
        {"action": "append", "text": "*CONTACT\nPAIR_A, PAIR_B"},
    ])
    diff = document_diff(before, after)
    assert diff["schema_version"] == "abaqus-deck-diff/v1"
    assert diff["changed"] is True
    assert diff["before_sha256"] != diff["after_sha256"]
    assert "STATIC" in diff["changed_keywords"]
    assert "CONTACT" in diff["changed_keywords"]
    assert any(item["action"] == "replace" for item in diff["changes"])
    assert any(item["action"] == "insert" for item in diff["changes"])
    assert diff["semantic_changes"]["contacts"]["added"][0]["keyword"] == "CONTACT"
    assert diff["impact"]["schema_version"] == "abaqus-deck-impact/v1"
    assert "analysis_step" in diff["impact"]["affected_families"]
    assert "contact" in diff["impact"]["affected_families"]
    assert diff["impact"]["preview_may_change"] is False


def test_document_diff_does_not_report_unchanged_entities_when_lines_shift():
    before = parse_document(SOURCE)
    after = edit_document(before, [
        {"action": "insert_before", "keyword": "STEP", "text": "*HEADING\ninserted"},
    ])
    diff = document_diff(before, after)
    assert diff["semantic_changes"] == {}
    assert diff["impact"]["affected_entities"] == []
