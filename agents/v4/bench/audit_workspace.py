"""Offline workspace context & skill audit (Agent Context Bench + Skill Reach + AgentSkills spec)."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

AGENTS_MD = Path.home() / ".codex" / "AGENTS.md"
SKILLS_DIR = Path.home() / ".agents" / "skills"

STOP = {
    "için", "ile", "veya", "olan", "bir", "kullan", "yap", "ilgili", "ve", "bu", "içinde", "olarak",
    "gibi", "ancak", "kadar", "üzerinden", "gerektiğinde", "when", "for", "and", "the", "use", "to", "in", "or", "with",
}


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-zA-ZçğıöşüÇĞİÖŞÜ0-9_-]{3,}", text.lower()) if w not in STOP]


def audit_context_and_skills(
    agents_md: Path = AGENTS_MD,
    skills_dir: Path = SKILLS_DIR,
) -> dict[str, Any]:
    """Run deterministic offline context-size, frontmatter spec, and Skill Reach lexical overlap checks."""
    agents_text = agents_md.read_text(encoding="utf-8")
    agents_stats = {
        "lines": len(agents_text.splitlines()),
        "chars": len(agents_text),
        "words": len(agents_text.split()),
        "est_tokens_chars_div_4": round(len(agents_text) / 4.0),
        "est_tokens_words_x_1_33": round(len(agents_text.split()) * 1.33),
        "measurement_note": "Character/word heuristic estimate (tiktoken not installed)",
    }

    spec_errors: list[str] = []
    skills_meta: dict[str, dict[str, Any]] = {}
    tier1_chars = 0
    total_body_chars = 0

    for sk_file in sorted(skills_dir.glob("*/SKILL.md")):
        folder = sk_file.parent.name
        txt = sk_file.read_text(encoding="utf-8")
        if not txt.startswith("---"):
            spec_errors.append(f"{folder}: missing YAML frontmatter")
            continue
        parts = txt.split("---", 2)
        if len(parts) < 3:
            spec_errors.append(f"{folder}: malformed YAML frontmatter")
            continue
        fm, body = parts[1], parts[2]
        name_m = re.search(r'^name:\s*"?(.*?)"?\s*$', fm, re.M)
        desc_m = re.search(r'^description:\s*"?(.*?)"?\s*$', fm, re.M)
        name = name_m.group(1).strip() if name_m else ""
        desc = desc_m.group(1).strip() if desc_m else ""
        if not name or not re.match(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$", name):
            spec_errors.append(f"{folder}: invalid agentskills name '{name}'")
        if not desc or len(desc) > 1024:
            spec_errors.append(f"{folder}: invalid description length {len(desc)}")
        tier1_chars += len(fm.strip())
        total_body_chars += len(body.strip())
        skills_meta[folder] = {
            "name": name,
            "desc": desc,
            "fm_chars": len(fm.strip()),
            "body_chars": len(body.strip()),
            "lines": len(txt.splitlines()),
        }

    # Check lexical description collisions (Skill Reach offline proxy)
    vecs = {k: Counter(_tokens(v["desc"])) for k, v in skills_meta.items()}
    names = sorted(vecs.keys())
    collisions: list[dict[str, Any]] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            va, vb = vecs[a], vecs[b]
            inter = set(va) & set(vb)
            union = set(va) | set(vb)
            jacc = len(inter) / max(1, len(union))
            if jacc >= 0.20:
                collisions.append({"a": a, "b": b, "jaccard": round(jacc, 3), "shared": sorted(inter)})

    # Check no stray .bak files inside active skill directories
    stray_baks = [p.as_posix() for p in skills_dir.rglob("*.bak*")]

    tool_reg = Path.home() / ".agents" / "TOOL_REGISTRY.md"
    tool_reg_chars = len(tool_reg.read_text(encoding="utf-8")) if tool_reg.exists() else 0
    refs_chars = sum(len(p.read_text(encoding="utf-8")) for p in sorted(skills_dir.glob("*/references/*.md")))
    broken_skill_links: list[str] = []
    for sk_file in sorted(skills_dir.glob("*/SKILL.md")):
        txt = sk_file.read_text(encoding="utf-8")
        for tgt in re.findall(r"\[[^\]]+\]\(([^)]+)\)", txt):
            t_clean = tgt.strip().split("#", 1)[0]
            if not t_clean or t_clean.startswith(("http://", "https://", "mailto:")):
                continue
            if not (sk_file.parent / t_clean).exists():
                broken_skill_links.append(f"{sk_file.parent.name}:{t_clean}")

    # Detect repeated policy markers across global rules/skills without altering them.
    policy_files: dict[str, str] = {"AGENTS.md": agents_text}
    prefs_path = Path.home() / ".agents" / "memory" / "PREFERENCES.md"
    if prefs_path.exists():
        policy_files["PREFERENCES.md"] = prefs_path.read_text(encoding="utf-8")
    for sk_file in sorted(skills_dir.glob("*/SKILL.md")):
        policy_files[f"skill:{sk_file.parent.name}"] = sk_file.read_text(encoding="utf-8")
    policy_markers = {
        "strict_opt_in_exception": r"olağanüstü zor görsel tasarım",
        "gpt_6_3_astra": r"gpt-6\.3-astra",
        "max_concurrent_1": r"max_concurrent=1",
        "no_paid_fallback": r"ücretli|paid fallback",
    }
    policy_duplication = {
        label: sorted(name for name, content in policy_files.items() if re.search(pat, content, re.I))
        for label, pat in policy_markers.items()
    }
    strict_opt_in_present = "Strict GPT/Codex Opt-In" in agents_text

    return {
        "agents_md": agents_stats,
        "strict_opt_in_present": strict_opt_in_present,
        "tool_registry_chars": tool_reg_chars,
        "skill_count": len(skills_meta),
        "tier1_metadata_chars": tier1_chars,
        "tier1_est_tokens_chars_div_4": round(tier1_chars / 4.0),
        "total_body_chars": total_body_chars,
        "references_chars": refs_chars,
        "spec_errors": spec_errors,
        "high_collisions": collisions,
        "broken_skill_links": broken_skill_links,
        "stray_bak_files": stray_baks,
        "policy_duplication": policy_duplication,
    }


if __name__ == "__main__":
    print(json.dumps(audit_context_and_skills(), indent=2, ensure_ascii=False))
