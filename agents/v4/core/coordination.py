"""Deterministic T3 supervisor-worker delegation contract, failure taxonomy, revision handoff, and diff-scoped test selection."""
from __future__ import annotations

import ast
import os
import posixpath
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .ripwire_cache import CallerCache

VALID_DELIVERY_STATUSES = frozenset({"PASS", "FAIL", "BLOCKED", "UNVERIFIED"})

COORDINATION_FAILURE_CODES = frozenset({
    "scope_drift",
    "duplicate_work",
    "missing_evidence",
    "stale_base_rev",
    "contradictory_findings",
    "premature_stop",
    "missing_verification",
    "lost_handoff",
})

INFRA_FAILURE_CODES = frozenset({
    "quota_exhausted",
    "timeout",
    "permission_denied",
    "provider_unavailable",
})

# High-risk shared core files that always require their security regression suites when modified.
_CRITICAL_FILE_TESTS: dict[str, tuple[str, ...]] = {
    "core/routing.py": (
        "tests/test_stage24_orchestration_reliability.py",
        "tests/test_stage25_decision_gate_enforcement.py",
        "tests/test_stage27_final_hardening.py",
        "tests/test_stage28_3_approval_closure.py",
    ),
    "core/kanban.py": (
        "tests/test_stage24_orchestration_reliability.py",
        "tests/test_stage27_final_hardening.py",
    ),
    "core/win_crypto.py": (
        "tests/test_stage28_6_win_crypto.py",
        "tests/test_windows_approval_integration.py",
    ),
    "core/skills_loop.py": (
        "tests/test_stage25_decision_gate_enforcement.py",
        "tests/test_stage28_3_approval_closure.py",
    ),
    "core/approval_client.py": (
        "tests/test_windows_approval_integration.py",
    ),
    "core/memory_index.py": (
        "tests/test_fts5_context_pack_wiring.py",
    ),
    "core/context_pack.py": (
        "tests/test_fts5_context_pack_wiring.py",
    ),
}

_RIPWIRE_TEST_LINE_RE = re.compile(r"^(tests/[^\s:]+\.py):\d+-\d+\s+")


def _norm_rel(path: str) -> str:
    raw = path.replace("\\", "/").strip()
    if not raw:
        return ""
    norm = posixpath.normpath(raw)
    return "" if norm == "." else norm


def _path_allowed(rel_path: str, allowed_paths: list[str]) -> bool:
    norm = _norm_rel(rel_path)
    if not norm or norm.startswith("/") or norm == ".." or norm.startswith("../"):
        return False
    for raw in allowed_paths:
        is_dir = raw.replace("\\", "/").endswith("/")
        pat = _norm_rel(raw)
        if not pat or pat.startswith("/") or pat == ".." or pat.startswith("../"):
            continue
        if is_dir:
            if norm.startswith(pat + "/"):
                return True
        elif norm == pat or norm.startswith(pat + "/"):
            return True
    return False


def _rev_matches(a: str, b: str, min_len: int = 7) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < min_len:
        return False
    return a.startswith(b) or b.startswith(a)


def evaluate_delegation_delivery(
    contract: dict[str, Any],
    delivery: dict[str, Any],
    *,
    current_head_rev: str | None = None,
) -> dict[str, Any]:
    """Deterministically verify a worker delivery against its delegation contract before supervisor acceptance."""
    status = str(delivery.get("status") or "").strip().upper()
    infra_error = str(delivery.get("infra_error") or "").strip().lower() or None
    failure_codes: list[str] = []

    if infra_error:
        code = infra_error if infra_error in INFRA_FAILURE_CODES else "provider_unavailable"
        return {
            "accepted": False,
            "verdict": "INFRA_BLOCKED",
            "retry_recommended": False,
            "failure_codes": [],
            "infra_codes": [code],
            "reason": f"infra_or_quota_block:{code}",
        }

    if status not in VALID_DELIVERY_STATUSES:
        failure_codes.append("premature_stop")

    expected_rev = str(contract.get("base_rev") or "").strip()
    reported_rev = str(delivery.get("base_rev") or "").strip()
    check_rev = str(current_head_rev or expected_rev).strip()
    if check_rev and reported_rev and not _rev_matches(reported_rev, check_rev):
        failure_codes.append("stale_base_rev")
    elif check_rev and not reported_rev:
        failure_codes.append("stale_base_rev")

    allowed_paths = [str(p) for p in (contract.get("allowed_paths") or []) if str(p).strip()]
    touched = [_norm_rel(str(p)) for p in (delivery.get("touched_files") or []) if str(p).strip()]
    if allowed_paths and any(not _path_allowed(p, allowed_paths) for p in touched):
        failure_codes.append("scope_drift")

    evidence_refs = [str(e).strip() for e in (delivery.get("evidence_refs") or []) if str(e).strip()]
    checks_run = [str(c).strip() for c in (delivery.get("checks_run") or []) if str(c).strip()]
    open_blockers = [str(b).strip() for b in (delivery.get("open_blockers") or []) if str(b).strip()]
    failed_checks = [str(f).strip() for f in (delivery.get("failed_checks") or []) if str(f).strip()]

    if status == "PASS":
        if contract.get("require_evidence", True) and not evidence_refs:
            failure_codes.append("missing_evidence")
        if contract.get("require_verification", True) and not checks_run:
            failure_codes.append("missing_verification")
        if open_blockers or failed_checks:
            failure_codes.append("contradictory_findings")

    if delivery.get("duplicate_of"):
        failure_codes.append("duplicate_work")

    # Deduplicate preserving order
    unique_codes = list(dict.fromkeys(failure_codes))
    if unique_codes:
        return {
            "accepted": False,
            "verdict": "REJECTED",
            "retry_recommended": False,
            "failure_codes": unique_codes,
            "infra_codes": [],
            "reason": ",".join(unique_codes),
        }

    accepted = status == "PASS"
    return {
        "accepted": accepted,
        "verdict": "ACCEPTED" if accepted else status,
        "retry_recommended": False,
        "failure_codes": [],
        "infra_codes": [],
        "reason": "verified_delivery" if accepted else f"worker_reported_{status.lower()}",
    }


def build_revision_handoff(
    *,
    head_rev: str,
    verified_checks: list[str],
    open_blockers: list[str],
    next_step: str,
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Create a compact revision-pinned session handoff record."""
    return {
        "schema": "v4-handoff-1",
        "ts": int(time.time()),
        "head_rev": str(head_rev).strip(),
        "verified_checks": [str(c).strip() for c in verified_checks if str(c).strip()][:8],
        "open_blockers": [str(b).strip() for b in open_blockers if str(b).strip()][:8],
        "next_step": str(next_step).strip()[:240],
        "evidence_refs": [str(e).strip() for e in (evidence_refs or []) if str(e).strip()][:8],
    }


def is_handoff_stale(handoff: dict[str, Any], current_head_rev: str) -> bool:
    """Return True if the handoff was recorded against a different revision (must re-verify)."""
    recorded = str(handoff.get("head_rev") or "").strip()
    curr = str(current_head_rev or "").strip()
    return not _rev_matches(recorded, curr)


def _resolve_ripwire_bin(ripwire_bin: str | Path | None = None) -> Path | None:
    if ripwire_bin is not None:
        p = Path(ripwire_bin)
        return p if p.is_file() else None
    local = Path.home() / ".agents" / "bin" / ("ripwire.exe" if os.name == "nt" else "ripwire")
    if local.is_file():
        return local
    found = shutil.which("ripwire")
    return Path(found) if found else None


def _extract_top_python_symbols(file_path: Path, limit: int = 8) -> list[str]:
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return []
    syms: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                syms.append(node.name)
                if len(syms) >= limit:
                    break
    return syms


def _git_changed_files(repo_root: Path, base_ref: str = "HEAD") -> list[str]:
    files: list[str] = []
    for cmd in (
        ["git", "-C", str(repo_root), "diff", "--name-only", base_ref],
        ["git", "-C", str(repo_root), "ls-files", "--others", "--exclude-standard"],
    ):
        try:
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=10)
            for line in out.splitlines():
                s = _norm_rel(line.strip())
                if s and s not in files:
                    files.append(s)
        except (OSError, subprocess.SubprocessError):
            continue
    return files


def select_diff_scoped_tests(
    repo_root: Path,
    *,
    base_ref: str = "HEAD",
    changed_files: list[str] | None = None,
    ripwire_bin: str | Path | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Select the minimal set of pytest test files affected by changed files using ripwire + AST fallback."""
    t0 = time.monotonic()
    root = Path(repo_root).resolve()
    changed = [_norm_rel(f) for f in (changed_files if changed_files is not None else _git_changed_files(root, base_ref)) if str(f).strip()]
    tests_dir = root / "tests"
    all_tests = (
        sorted(_norm_rel(str(p.relative_to(root))) for p in tests_dir.glob("test_*.py"))
        if tests_dir.is_dir()
        else []
    )
    all_tests_set = set(all_tests)

    selected: list[str] = []
    reasons: dict[str, list[str]] = {}
    method = "none"

    def _add(tpath: str, why: str) -> None:
        nt = _norm_rel(tpath)
        if nt in all_tests_set:
            if nt not in selected:
                selected.append(nt)
            reasons.setdefault(nt, [])
            if why not in reasons[nt]:
                reasons[nt].append(why)

    rw = _resolve_ripwire_bin(ripwire_bin)
    ripwire_used = False
    cache = None

    # Keep one snapshot per successful read, local to this selection.
    test_text: dict[str, str] = {}
    for rel in changed:
        if rel in all_tests_set:
            _add(rel, "directly_modified_test")
            continue
        for crit_test in _CRITICAL_FILE_TESTS.get(rel, ()):
            _add(crit_test, f"critical_core_map:{rel}")

        abs_f = root / rel
        mod_stem = Path(rel).stem
        # 1. Try ripwire --callers on top public Python symbols (fast native graph lookup)
        if rw is not None and rel.endswith(".py") and abs_f.is_file():
            for sym in _extract_top_python_symbols(abs_f, limit=5):
                if use_cache and cache is None:
                    cache = CallerCache(root, rw)
                if cache is not None and sym in cache.rows:
                    cache.hits += 1
                    ripwire_used = True
                    for path in cache.rows[sym]:
                        _add(path, f"ripwire_caller:{sym}")
                    continue
                try:
                    proc = subprocess.run(
                        [str(rw), str(root), f"--callers={sym}", "--format=lines"],
                        capture_output=True,
                        text=True,
                        timeout=8,
                        check=False,
                    )
                    if proc.returncode == 0:
                        ripwire_used = True
                        paths = []
                        for line in proc.stdout.splitlines():
                            m = _RIPWIRE_TEST_LINE_RE.match(line.strip())
                            if m:
                                paths.append(m.group(1))
                                _add(m.group(1), f"ripwire_caller:{sym}")
                        if cache is not None and cache.key is not None:
                            cache.rows[sym] = paths
                            cache.dirty = True
                except (OSError, subprocess.SubprocessError):
                    break

        # 2. Deterministic static import / stem scan across tests/test_*.py (works offline without ripwire)
        if mod_stem and all_tests:
            mod_pat = re.compile(rf"\b{re.escape(mod_stem)}\b")
            for t_rel in all_tests:
                try:
                    if t_rel not in test_text:
                        test_text[t_rel] = (root / t_rel).read_text(encoding="utf-8", errors="replace")
                    txt = test_text[t_rel]
                except OSError:
                    continue
                # Check the original word boundaries only at literal candidates.
                pos = txt.find(mod_stem)
                while pos >= 0:
                    if mod_pat.match(txt, pos):
                        _add(t_rel, f"static_ref:{mod_stem}")
                        break
                    pos = txt.find(mod_stem, pos + 1)

    if cache is not None and not cache.finish():
        return select_diff_scoped_tests(
            root, base_ref=base_ref, changed_files=changed_files,
            ripwire_bin=ripwire_bin, use_cache=False,
        )
    if selected:
        method = "ripwire+static" if ripwire_used else "static_fallback"
    fallback_full = bool(changed) and not selected

    return {
        "ok": True,
        "changed_files": changed,
        "selected_tests": selected,
        "selected_count": len(selected),
        "total_test_files": len(all_tests),
        "fallback_full_suite": fallback_full,
        "method": method,
        "reasons": reasons,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
    }
