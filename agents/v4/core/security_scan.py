"""On-demand, non-destructive security wrappers for Gitleaks (redacted) and OSV-Scanner (offline-first)."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

GITLEAKS_EXE = Path.home() / ".agents" / "bin" / "gitleaks.exe"
OSV_EXE = Path.home() / ".agents" / "bin" / "osv-scanner.exe"


def run_gitleaks_scan(
    target_path: Path,
    mode: str = "dir",
    log_opts: str = "",
) -> dict[str, Any]:
    """Run read-only on-demand Gitleaks scan with mandatory 100% redaction and zero raw secret output."""
    if not GITLEAKS_EXE.exists():
        return {"ok": False, "error": "gitleaks.exe not found", "findings": []}
    if mode not in {"dir", "git"}:
        raise ValueError(f"Unsupported gitleaks mode: {mode}")

    target = Path(target_path).resolve()
    with tempfile.TemporaryDirectory(prefix="v4_gl_") as td:
        rep_file = Path(td) / "report.json"
        cmd = [
            str(GITLEAKS_EXE),
            mode,
            str(target),
            "--no-banner",
            "--redact=100",
            "--report-format",
            "json",
            "--report-path",
            str(rep_file),
            "--exit-code",
            "1",
        ]
        if mode == "git" and log_opts:
            cmd.extend(["--log-opts", log_opts])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        raw_items: list[dict[str, Any]] = []
        if rep_file.exists():
            txt = rep_file.read_text(encoding="utf-8", errors="replace").strip()
            if txt.startswith("["):
                raw_items = json.loads(txt)

    # Return only metadata (rule, file, line, commit) — NEVER include secret values or raw matched lines
    findings = [
        {
            "rule_id": str(it.get("RuleID", "")),
            "file": str(it.get("File", "")),
            "line": int(it.get("StartLine", 0)),
            "commit": str(it.get("Commit", ""))[:12],
            "redacted": True,
        }
        for it in raw_items
    ]
    return {
        "ok": res.returncode in {0, 1},
        "mode": mode,
        "leaks_found": len(findings),
        "findings": findings,
        "redacted_enforced": True,
    }


def run_osv_scan(
    target_path: Path,
    lockfile: str | None = None,
    offline: bool = True,
    update_db: bool = False,
) -> dict[str, Any]:
    """Run read-only on-demand OSV-Scanner (offline-first, --no-call-analysis=all, no auto-upgrade)."""
    if not OSV_EXE.exists():
        return {"ok": False, "error": "osv-scanner.exe not found", "vulnerabilities": []}

    target = Path(target_path).resolve()
    cmd = [
        str(OSV_EXE),
        "scan",
        "--format",
        "json",
        "--no-call-analysis=all",
    ]
    if update_db:
        cmd.extend(["--offline-vulnerabilities", "--download-offline-databases"])
    elif offline:
        cmd.append("--offline")
    if lockfile:
        cmd.extend(["-L", str((target / lockfile).resolve() if not Path(lockfile).is_absolute() else Path(lockfile))])
    else:
        cmd.extend(["-r", str(target)])

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    raw = (res.stdout or "").strip()
    vulns: list[dict[str, Any]] = []
    if raw.startswith("{"):
        data = json.loads(raw)
        for r in data.get("results", []):
            src = r.get("source", {}).get("path", "")
            for pkg in r.get("packages", []):
                pinfo = pkg.get("package", {})
                for v in pkg.get("vulnerabilities", []):
                    sev = [s.get("score") for s in v.get("severity", []) if s.get("score")]
                    db_sev = v.get("database_specific", {}).get("severity", "")
                    vulns.append({
                        "id": v.get("id", ""),
                        "package": pinfo.get("name", ""),
                        "version": pinfo.get("version", ""),
                        "ecosystem": pinfo.get("ecosystem", ""),
                        "severity": db_sev or (sev[0] if sev else "UNKNOWN"),
                        "summary": str(v.get("summary", ""))[:160],
                        "source": src,
                    })

    return {
        "ok": res.returncode in {0, 1},
        "offline": offline and not update_db,
        "vulnerabilities_found": len(vulns),
        "vulnerabilities": vulns,
        "stderr_note": "" if res.returncode in {0, 1} else (res.stderr or "")[-300:],
    }
