"""Regression checks for the parameter names in Studio's shipped tool examples."""
import hashlib
import json
from pathlib import Path
import re


def test_bundled_examples_and_runtime_digests():
    studio = Path(__file__).resolve().parents[3] / "apps/studio"
    skills = studio / "skills/particraft-unified"
    digests = json.loads((studio / "runtime/bundled-skill-digests.json").read_bytes())
    entry, contact, inputs = files = [skills / name for name in (
        "SKILL.md", "references/postprocess-and-appearance.md", "references/unified-solver-inputs.md")]
    for path in files:
        assert hashlib.sha256(path.read_bytes()).hexdigest() in digests[path.relative_to(studio / "skills").as_posix()]
    text = entry.read_text(encoding="utf8")
    assert "since_seq=" in text and "after_seq" not in text
    assert re.search(r"get_solver_results\(query=.*?field_id=", text) and not re.search(r"\bfield=", text)
    contact_text = contact.read_text(encoding="utf8")
    assert "query_solver_contact_forces(source_path=" in contact_text
    assert "query_solver_contact_forces(job_id=" not in contact_text
    for doc in (text, inputs.read_text(encoding="utf8")):
        assert '"initial_dt_s"' in doc and '"dt_s"' not in doc
