"""Hash-cached, zero-bloat engineering document extractor reusing existing Codex Python doc libs & pdftotext."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from .memory_index import is_private_markdown
from .sandbox import SandboxViolation, resolve_safe_read_path, sha256_short

_CODEX_PY_CANDIDATE = Path.home() / ".cache" / "codex-runtimes" / "codex-primary-runtime" / "dependencies" / "python" / "python.exe"
CODEX_PYTHON = _CODEX_PY_CANDIDATE if _CODEX_PY_CANDIDATE.exists() else Path(sys.executable)
PDFTOTEXT_EXE = Path(r"C:\Program Files\Git\ucrt64\bin\pdftotext.exe")
EXTRACTOR_VERSION = 1


def extract_document(
    project_root: Path,
    rel_path: str,
    cache_dir: Path,
) -> dict[str, Any]:
    """Extract Markdown-structured text with page/sheet refs and SHA-256 caching (local only, no external calls)."""
    target = resolve_safe_read_path(project_root, rel_path)
    raw_bytes = target.read_bytes()
    ext = target.suffix.lower()
    if ext == ".md" and is_private_markdown(raw_bytes.decode("utf-8", errors="replace"), rel_path):
        raise SandboxViolation(f"Private/gizli markdown file access blocked: {rel_path}")
    sha = sha256_short(raw_bytes, 16)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{sha}_{target.suffix.lstrip('.').lower()}_v{EXTRACTOR_VERSION}.json"
    if cache_file.exists():
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        data["cached"] = True
        return data

    warnings: list[str] = []
    markdown = ""

    if ext in {".md", ".txt", ".csv", ".json"}:
        markdown = target.read_text(encoding="utf-8", errors="replace")
    elif ext in {".pdf", ".docx", ".xlsx"} and CODEX_PYTHON.exists():
        helper = (
            "import json, sys, pathlib\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "ext = p.suffix.lower()\n"
            "out = {'pages': [], 'warnings': []}\n"
            "if ext == '.pdf':\n"
            "    import pdfplumber\n"
            "    with pdfplumber.open(p) as pdf:\n"
            "        for i, pg in enumerate(pdf.pages, 1):\n"
            "            txt = (pg.extract_text() or '').strip()\n"
            "            tbls = pg.extract_tables() or []\n"
            "            if not txt and not tbls:\n"
            "                out['warnings'].append(f'Page {i}: no extractable text (scanned/diagram — inspect original PDF via pdftoppm)')\n"
            "            md = f'## Page {i}\\n' + txt\n"
            "            for ti, tb in enumerate(tbls, 1):\n"
            "                rows = [' | '.join((c or '').replace('\\n', ' ') for c in r) for r in tb if r]\n"
            "                if rows:\n"
            "                    md += f'\\n### Table {ti}\\n' + '\\n'.join(rows)\n"
            "            out['pages'].append(md)\n"
            "elif ext == '.docx':\n"
            "    import docx\n"
            "    d = docx.Document(str(p))\n"
            "    parts = [para.text for para in d.paragraphs if para.text.strip()]\n"
            "    for ti, t in enumerate(d.tables, 1):\n"
            "        parts.append(f'### Table {ti}')\n"
            "        for row in t.rows:\n"
            "            parts.append(' | '.join(c.text.strip() for c in row.cells))\n"
            "    out['pages'].append('\\n'.join(parts))\n"
            "elif ext == '.xlsx':\n"
            "    import openpyxl\n"
            "    wb = openpyxl.load_workbook(str(p), data_only=True, read_only=True)\n"
            "    for sname in wb.sheetnames:\n"
            "        ws = wb[sname]\n"
            "        rows = []\n"
            "        for r in ws.iter_rows(max_row=200, values_only=True):\n"
            "            if any(v is not None for v in r):\n"
            "                rows.append(' | '.join('' if v is None else str(v) for v in r))\n"
            "        out['pages'].append(f'## Sheet: {sname}\\n' + '\\n'.join(rows))\n"
            "print(json.dumps(out, ensure_ascii=False))\n"
        )
        res = subprocess.run([str(CODEX_PYTHON), "-c", helper, str(target)], capture_output=True, text=True, timeout=30)
        if res.returncode == 0 and res.stdout.strip():
            parsed = json.loads(res.stdout)
            markdown = "\n\n".join(parsed.get("pages", []))
            warnings.extend(parsed.get("warnings", []))
        elif ext == ".pdf" and PDFTOTEXT_EXE.exists():
            res2 = subprocess.run([str(PDFTOTEXT_EXE), str(target), "-"], capture_output=True, text=True, timeout=20)
            markdown = res2.stdout
            warnings.append("Fallback pdftotext used; tables/layout may be degraded")
        else:
            warnings.append(f"Extraction failed: {res.stderr.strip()[:200]}")
    else:
        warnings.append(f"Unsupported or missing extractor for {ext}")

    if not markdown.strip():
        warnings.append("Empty extracted text: inspect original document directly")
    warnings.append("Engineering note: verify equations, CAD/schematics, and complex tables against original document.")

    result = {
        "source": rel_path,
        "sha256_16": sha,
        "extractor_version": EXTRACTOR_VERSION,
        "cached": False,
        "markdown": markdown,
        "warnings": warnings,
    }
    cache_file.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result
