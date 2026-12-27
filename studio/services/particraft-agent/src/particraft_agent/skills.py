"""Native read-only skill loader tool for PartiCraft Agent."""

from __future__ import annotations

import os
from pathlib import Path
import re


_RETIRED_BUILTIN_SKILLS: frozenset[str] = frozenset()
_VALID_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def parse_skill_frontmatter(raw_text: str, fallback_name: str) -> tuple[str, str]:
    """Extract (name, description) from SKILL.md YAML frontmatter."""
    name = fallback_name
    description = ""
    stripped = raw_text.lstrip("\ufeff")
    if not stripped.startswith("---"):
        return name, description
    lines = stripped.splitlines()
    end_idx = -1
    for idx in range(1, min(len(lines), 80)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        return name, description

    current_key = ""
    folded_parts: list[str] = []
    for line in lines[1:end_idx]:
        if current_key and (line.startswith("  ") or line.startswith("\t")):
            folded_parts.append(line.strip())
            continue
        if current_key and folded_parts:
            joined = " ".join(folded_parts).strip()
            if current_key == "description":
                description = joined
            elif current_key == "name" and joined:
                name = joined
            current_key = ""
            folded_parts = []
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key in {"name", "description"}:
            if val in {">", ">-", "|", "|-", ""}:
                current_key = key
                folded_parts = []
            elif key == "name" and val:
                name = val
            elif key == "description":
                description = val
    if current_key and folded_parts:
        joined = " ".join(folded_parts).strip()
        if current_key == "description":
            description = joined
        elif current_key == "name" and joined:
            name = joined
    return name, description


def _studio_root_from_package(here: Path | None = None) -> Path | None:
    resolved_here = (here or Path(__file__)).resolve()
    if len(resolved_here.parents) >= 5:
        candidate = resolved_here.parents[4]
        if (candidate / "apps" / "studio" / "skills").is_dir() or (
            candidate / ".local" / "runtime" / "skills"
        ).is_dir():
            return candidate
    return None


def _list_reference_files(skill_dir: Path) -> list[str]:
    refs: list[str] = []
    try:
        resolved_root = skill_dir.resolve()
        for child in sorted(skill_dir.rglob("*")):
            if child.name == "SKILL.md":
                continue
            if "__pycache__" in child.parts or child.suffix.lower() == ".pyc":
                continue
            try:
                resolved_child = child.resolve()
            except OSError:
                continue
            if not resolved_child.is_relative_to(resolved_root) or not resolved_child.is_file():
                continue
            rel = resolved_child.relative_to(resolved_root).as_posix()
            refs.append(rel)
    except OSError:
        return []
    return refs


def discover_skills(
    *,
    state_dir: Path | None = None,
    project_dir: str | Path | None = None,
) -> dict[str, dict]:
    """Discover builtin, user, and project skills using the same priority as DesktopExtensions.list_sources."""
    runtime_env = os.environ.get("PARTICRAFT_RUNTIME_ROOT")
    builtin_roots: list[Path] = []
    if runtime_env:
        builtin_roots.append(Path(runtime_env) / "skills")
    else:
        candidates: list[Path] = []
        if state_dir is not None:
            candidates.append(Path(state_dir).parent.parent / "runtime" / "skills")
        candidates.extend([
            Path.cwd() / ".local" / "runtime" / "skills",
            Path.cwd() / "apps" / "studio" / "skills",
        ])
        here = Path(__file__).resolve()
        studio_root = _studio_root_from_package(here)
        if studio_root is not None:
            candidates.extend([
                studio_root / ".local" / "runtime" / "skills",
                studio_root / "apps" / "studio" / "skills",
            ])
        if len(here.parents) >= 5:
            candidates.append(here.parents[4] / "skills")
        for cand in candidates:
            if cand.is_dir():
                builtin_roots.append(cand)
                break

    found: dict[str, dict] = {}
    seen_dirs: set[Path] = set()

    def _register_dir(skill_dir: Path, source: str, allowed_root: Path) -> None:
        if skill_dir.name in _RETIRED_BUILTIN_SKILLS:
            return
        try:
            allowed_resolved = allowed_root.resolve()
            resolved = skill_dir.resolve()
        except OSError:
            return
        if not resolved.is_relative_to(allowed_resolved) or not resolved.is_dir():
            return
        if resolved in seen_dirs:
            return
        skill_md = skill_dir / "SKILL.md"
        try:
            resolved_md = skill_md.resolve()
            resolved_md_from_root = (resolved / "SKILL.md").resolve() if resolved != skill_dir else resolved_md
        except OSError:
            return
        if (
            not resolved_md.is_relative_to(resolved)
            or not resolved_md_from_root.is_relative_to(resolved)
            or not resolved_md.is_file()
        ):
            return
        try:
            raw_text = resolved_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        name, description = parse_skill_frontmatter(raw_text, skill_dir.name)
        key = name or skill_dir.name
        if key in found:
            return
        seen_dirs.add(resolved)
        found[key] = {
            "name": key,
            "dir_name": skill_dir.name,
            "description": description,
            "source": source,
            "dir": resolved,
            "references": _list_reference_files(resolved),
        }

    # 1. Builtin runtime/source skills
    for b_root in builtin_roots:
        if not b_root.is_dir():
            continue
        try:
            children = sorted(b_root.iterdir())
        except OSError:
            continue
        for child in children:
            _register_dir(child, "builtin", allowed_root=b_root)

    # 2. Staged builtin fallback + user global skills under state_dir/config/skills
    if state_dir is not None:
        state_path = Path(state_dir)
        config_skills = state_path / "config" / "skills"
        config_ok = False
        if config_skills.is_dir():
            try:
                config_ok = config_skills.resolve().is_relative_to(state_path.resolve())
            except OSError:
                config_ok = False
        if config_ok:
            staged_unified = config_skills / "particraft-unified"
            if "particraft-unified" not in found and staged_unified.is_dir():
                _register_dir(staged_unified, "builtin", allowed_root=config_skills)
            try:
                children = sorted(config_skills.iterdir())
            except OSError:
                children = []
            for child in children:
                _register_dir(child, "user", allowed_root=config_skills)

    # 3. Project-scoped skills (.particraft/skills, .agents/skills)
    if project_dir:
        proj_path = Path(project_dir)
        if proj_path.is_absolute() and proj_path.is_dir():
            try:
                proj_resolved = proj_path.resolve()
            except OSError:
                proj_resolved = None
            if proj_resolved is not None:
                for rel_sub in (".particraft/skills", ".agents/skills"):
                    p_skills = proj_path / rel_sub
                    if not p_skills.is_dir():
                        continue
                    try:
                        p_skills_resolved = p_skills.resolve()
                    except OSError:
                        continue
                    if not p_skills_resolved.is_relative_to(proj_resolved):
                        continue
                    try:
                        children = sorted(p_skills.iterdir())
                    except OSError:
                        continue
                    for child in children:
                        _register_dir(child, "project", allowed_root=p_skills)

    return found


def _validate_relative_reference(raw_ref: str) -> tuple[bool, str]:
    ref = raw_ref.strip().replace("\\", "/")
    if not ref or "\x00" in ref:
        return False, "Reference filename must be a non-empty relative path."
    if ref.startswith("/") or ref.startswith("~") or ":" in ref:
        return False, "Absolute or drive-qualified reference paths are forbidden."
    parts = [part for part in ref.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return False, "Path traversal ('..') is forbidden in reference."
    return True, "/".join(parts)


class SkillLoader:
    """Native read-only tool allowing the model to list and read builtin/user/project skills."""

    name = "load_skill"

    def __init__(self, session, extensions=None):
        self.session = session
        self.extensions = extensions

    def model_tool(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "Read built-in or workspace engineering skill manuals (e.g. 'particraft-unified' SKILL.md "
                    "and references such as 'unified-solver-inputs.md', 'cad-sdk-recipes.md', "
                    "'postprocess-and-appearance.md'). Omit skill or pass 'list' to list available skills."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "skill": {
                            "type": "string",
                            "description": (
                                "Skill name to read (e.g. 'particraft-unified'). "
                                "Omit or pass 'list' to enumerate all available skills and references."
                            ),
                        },
                        "reference": {
                            "type": "string",
                            "description": (
                                "Optional reference file inside the skill (e.g. 'unified-solver-inputs.md' "
                                "or 'references/cad-sdk-recipes.md')."
                            ),
                        },
                    },
                    "additionalProperties": False,
                },
            },
        }

    def _state_dir(self) -> Path | None:
        ext = self.extensions
        if ext is not None and getattr(ext, "state_dir", None):
            return Path(ext.state_dir)
        return None

    async def call(self, arguments: dict, **kwargs) -> dict:
        raw_skill = arguments.get("skill")
        raw_ref = arguments.get("reference")
        if raw_skill is not None and not isinstance(raw_skill, str):
            return {"isError": True, "message": "Argument 'skill' must be a string."}
        if raw_ref is not None and not isinstance(raw_ref, str):
            return {"isError": True, "message": "Argument 'reference' must be a string."}

        skill_arg = (raw_skill or "").strip()
        ref_arg = (raw_ref or "").strip()

        project_dir = getattr(self.session, "cwd", None) if self.session is not None else None
        skills = discover_skills(state_dir=self._state_dir(), project_dir=project_dir)

        # List mode when skill is omitted/empty/'list' and no reference is requested
        if (not skill_arg or skill_arg.lower() == "list") and not ref_arg:
            listing = []
            for key in sorted(skills):
                item = skills[key]
                ref_basenames = [Path(r).name for r in item["references"]]
                listing.append({
                    "name": item["name"],
                    "description": item["description"],
                    "source": item["source"],
                    "references": ref_basenames,
                })
            return {
                "structuredContent": {
                    "ok": True,
                    "skills": listing,
                    "hint": (
                        "Call load_skill(skill='particraft-unified') to read SKILL.md, or "
                        "load_skill(skill='particraft-unified', reference='<filename>') to read a reference file."
                    ),
                }
            }

        # Default to particraft-unified when caller specifies reference without skill
        target_skill_name = skill_arg if skill_arg and skill_arg.lower() != "list" else "particraft-unified"
        if (
            "\x00" in target_skill_name
            or "/" in target_skill_name
            or "\\" in target_skill_name
            or ".." in target_skill_name
            or not _VALID_SKILL_NAME_RE.fullmatch(target_skill_name)
        ):
            return {"isError": True, "message": f"Invalid skill name: {target_skill_name!r}"}

        entry = skills.get(target_skill_name)
        if entry is None:
            for item in skills.values():
                if item["dir_name"] == target_skill_name:
                    entry = item
                    break
        if entry is None:
            return {
                "isError": True,
                "message": f"Skill {target_skill_name!r} not found.",
                "available_skills": sorted(skills),
            }

        try:
            skill_root = entry["dir"].resolve()
        except OSError:
            return {"isError": True, "message": f"SKILL.md is unavailable for skill {entry['name']!r}."}
        if not ref_arg:
            try:
                target_file = (skill_root / "SKILL.md").resolve()
            except OSError:
                return {"isError": True, "message": f"SKILL.md is unavailable for skill {entry['name']!r}."}
            if not target_file.is_relative_to(skill_root) or not target_file.is_file():
                return {"isError": True, "message": f"SKILL.md is unavailable for skill {entry['name']!r}."}
            try:
                text = target_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return {"isError": True, "message": f"SKILL.md is unavailable for skill {entry['name']!r}."}
            return {
                "structuredContent": {
                    "ok": True,
                    "skill": entry["name"],
                    "source": entry["source"],
                    "file": "SKILL.md",
                    "references": [Path(r).name for r in entry["references"]],
                    "content": text,
                }
            }

        ok_rel, norm_ref = _validate_relative_reference(ref_arg)
        if not ok_rel:
            return {"isError": True, "message": norm_ref}

        candidates = [skill_root / norm_ref]
        if "/" not in norm_ref:
            candidates.append(skill_root / "references" / norm_ref)

        resolved_target: Path | None = None
        for cand in candidates:
            try:
                resolved_cand = cand.resolve()
            except OSError:
                continue
            if not resolved_cand.is_relative_to(skill_root):
                return {"isError": True, "message": "Reference path escapes skill directory."}
            if resolved_cand.is_file():
                resolved_target = resolved_cand
                break

        if resolved_target is None:
            return {
                "isError": True,
                "message": f"Reference {ref_arg!r} not found in skill {entry['name']!r}.",
                "available_references": [Path(r).name for r in entry["references"]],
            }

        try:
            text = resolved_target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return {"isError": True, "message": f"Reference {ref_arg!r} could not be read."}
        rel_posix = resolved_target.relative_to(skill_root).as_posix()
        return {
            "structuredContent": {
                "ok": True,
                "skill": entry["name"],
                "source": entry["source"],
                "file": rel_posix,
                "references": [Path(r).name for r in entry["references"]],
                "content": text,
            }
        }
