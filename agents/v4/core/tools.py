"""Safe, read-only-on-project tool dispatcher for V4 local workers."""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .code_intel import lookup_symbol, structural_search
from .doc_intel import extract_document
from .memory_index import is_private_markdown, search_memory_passages
from .sandbox import (
    SKIP_DIRS,
    SandboxViolation,
    is_secret_path,
    project_cache_key,
    redact_secret_text,
    sha256_short,
    resolve_safe_read_path,
    resolve_safe_write_path,
    sanitize_untrusted_text,
)
from .static_scan import scan_python_candidates


class ToolDispatcher:
    """Executes only allowlisted, profile-permitted, sandboxed tools."""

    def __init__(self, project_root: Path, reports_dir: Path, allowed_tools: list[str], security_cfg: dict[str, Any]):
        self.project_root = Path(os.path.realpath(project_root))
        self.reports_dir = Path(os.path.realpath(reports_dir))
        self.allowed_tools = set(allowed_tools)
        self.security_cfg = security_cfg
        self._read_cache: dict[tuple[str, int, int], tuple[str, str]] = {}
        self.observed_reads: dict[str, list[tuple[int, int]]] = {}
        self.observed_files: set[str] = set()
        self.observed_tools: list[str] = []
        self.max_tool_chars = int(security_cfg.get("max_tool_output_chars", 16000))

    @staticmethod
    def _norm_rel(rel_path: str) -> str:
        norm = rel_path.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        return norm

    def record_observed(self, rel_path: str, start_line: int = 1, end_line: int = 1) -> None:
        norm = self._norm_rel(rel_path)
        self.observed_files.add(norm)
        self.observed_reads.setdefault(norm, []).append((start_line, end_line))

    def get_coverage_summary(self, target_files: list[str] | None = None) -> dict[str, Any]:
        targets = [self._norm_rel(f) for f in (target_files or []) if f]
        if targets:
            covered = [f for f in targets if f in self.observed_files]
            ratio = round(len(covered) / len(targets), 3)
        else:
            covered = sorted(self.observed_files)
            ratio = 1.0 if covered else 0.0
        return {
            "observed_files": sorted(self.observed_files),
            "target_files_total": len(targets),
            "target_files_observed": len(covered),
            "coverage_ratio": ratio,
            "tools_used": list(self.observed_tools),
        }

    def schemas(self) -> list[dict[str, Any]]:
        """Return Ollama-compatible tool definitions filtered by profile allowlist."""
        catalog = {
            "list_files": {
                "type": "function",
                "function": {
                    "name": "list_files",
                    "description": "List non-secret files in the project (read-only).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "subdir": {"type": "string", "default": "."},
                            "max_entries": {"type": "integer", "default": 100},
                        },
                    },
                },
            },
            "read_file": {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a line range from a project file (read-only).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "start_line": {"type": "integer", "default": 1},
                            "end_line": {"type": "integer", "default": 120},
                        },
                        "required": ["path"],
                    },
                },
            },
            "search_code": {
                "type": "function",
                "function": {
                    "name": "search_code",
                    "description": "Search regex pattern across non-secret project files.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string"},
                            "max_hits": {"type": "integer", "default": 30},
                        },
                        "required": ["pattern"],
                    },
                },
            },
            "git_diff": {
                "type": "function",
                "function": {
                    "name": "git_diff",
                    "description": "Read git diff (read-only).",
                    "parameters": {
                        "type": "object",
                        "properties": {"rev": {"type": "string", "default": "HEAD~1..HEAD"}},
                    },
                },
            },
            "git_log": {
                "type": "function",
                "function": {
                    "name": "git_log",
                    "description": "Read recent git commits (read-only).",
                    "parameters": {
                        "type": "object",
                        "properties": {"limit": {"type": "integer", "default": 10}},
                    },
                },
            },
            "read_test_results": {
                "type": "function",
                "function": {
                    "name": "read_test_results",
                    "description": "Read a test result JSON/XML/log file in the project.",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                },
            },
            "read_linter_results": {
                "type": "function",
                "function": {
                    "name": "read_linter_results",
                    "description": "Read a linter output JSON/log file in the project.",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                },
            },
            "web_fetch": {
                "type": "function",
                "function": {
                    "name": "web_fetch",
                    "description": "Fetch read-only text from an allowlisted HTTPS documentation domain.",
                    "parameters": {
                        "type": "object",
                        "properties": {"url": {"type": "string"}},
                        "required": ["url"],
                    },
                },
            },
            "structural_search": {
                "type": "function",
                "function": {
                    "name": "structural_search",
                    "description": "AST structural code search using ast-grep (read-only).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "pattern": {"type": "string"},
                            "lang": {"type": "string"},
                        },
                        "required": ["pattern"],
                    },
                },
            },
            "symbol_lookup": {
                "type": "function",
                "function": {
                    "name": "symbol_lookup",
                    "description": "Find Python symbol definitions and referencing files using hash-cached index.",
                    "parameters": {
                        "type": "object",
                        "properties": {"symbol": {"type": "string"}},
                        "required": ["symbol"],
                    },
                },
            },
            "read_static_candidates": {
                "type": "function",
                "function": {
                    "name": "read_static_candidates",
                    "description": "Run incremental read-only Ruff bug/security pre-scan (no auto-fix).",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            "read_document": {
                "type": "function",
                "function": {
                    "name": "read_document",
                    "description": "Extract structured text/tables from PDF, DOCX, XLSX, MD, TXT, CSV, or JSON with SHA-256 caching.",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                },
            },
            "search_memory": {
                "type": "function",
                "function": {
                    "name": "search_memory",
                    "description": "Search Markdown memory passages using on-demand FTS5 index (private notes excluded).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "limit": {"type": "integer", "default": 5},
                        },
                        "required": ["query"],
                    },
                },
            },
        }
        has_git = (self.project_root / ".git").exists()
        return [
            catalog[name]
            for name in sorted(self.allowed_tools)
            if name in catalog and (has_git or name not in {"git_diff", "git_log"})
        ]

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a tool call with hard allowlist and sandbox checks."""
        if name not in self.allowed_tools:
            return {"ok": False, "error": f"Tool '{name}' is not permitted for this profile"}
        try:
            fn = getattr(self, f"_tool_{name}", None)
            if fn is None:
                return {"ok": False, "error": f"Unknown tool: {name}"}
            self.observed_tools.append(name)
            return {"ok": True, "result": fn(args or {})}
        except SandboxViolation as exc:
            return {"ok": False, "error": f"SANDBOX_BLOCKED: {exc}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _tool_list_files(self, args: dict[str, Any]) -> list[str]:
        subdir = str(args.get("subdir", ".") or ".")
        max_entries = min(int(args.get("max_entries", 100)), 300)
        base = self.project_root if subdir in (".", "") else resolve_safe_read_path(self.project_root, subdir)
        out: list[str] = []
        for root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS]
            for f in sorted(files):
                p = Path(root) / f
                try:
                    rel = p.relative_to(self.project_root).as_posix()
                except ValueError:
                    continue
                if is_secret_path(rel):
                    continue
                out.append(rel)
                if len(out) >= max_entries:
                    return out
        return out

    def retain_visible_reads(self, visible: set[str]) -> None:
        """Suppress a repeated read only if its evidence survives the next tool turn."""
        self._read_cache = {k: pair for k, pair in self._read_cache.items() if pair[1] in visible}

    def _tool_read_file(self, args: dict[str, Any]) -> str:
        rel = str(args["path"])
        target = resolve_safe_read_path(self.project_root, rel)
        start = max(1, int(args.get("start_line", 1)))
        end = min(start + 199, int(args.get("end_line", start + 119)))
        cache_key = (rel, start, end)
        data = target.read_bytes()
        digest = sha256_short(data, 32)
        raw_text = data.decode("utf-8", errors="replace")
        if target.suffix.lower() == ".md" and is_private_markdown(raw_text, rel):
            raise SandboxViolation(f"Private/gizli markdown note blocked: {rel}")
        if cache_key in self._read_cache and self._read_cache[cache_key][0] == digest:
            return f"[CACHED_SAME_TASK source={rel} lines={start}-{end}; already provided earlier]"
        lines = raw_text.splitlines()
        actual_end = min(end, len(lines))
        snippet = "\n".join(f"{i}: {redact_secret_text(lines[i - 1])}" for i in range(start, actual_end + 1))
        if len(snippet) > self.max_tool_chars:
            # A partial line is useful context, but cannot attest to the unseen suffix.
            snippet = snippet[:self.max_tool_chars]
            actual_end = start - 1 + snippet.count("\n")
            snippet += f"\n[TRUNCATED: line {actual_end + 1} incomplete, {len(lines)} total]"
        elif actual_end < len(lines):
            snippet += f"\n[TRUNCATED: showing lines {start}-{actual_end} of {len(lines)} total]"
        res = sanitize_untrusted_text(snippet, rel)
        self._read_cache[cache_key] = (digest, res)
        if actual_end >= start:
            self.record_observed(rel, start, actual_end)
        return res

    def _tool_search_code(self, args: dict[str, Any]) -> str:
        pat = re.compile(str(args["pattern"]))
        max_hits = min(int(args.get("max_hits", 30)), 100)
        hits: list[str] = []
        truncated = False
        for rel in self._tool_list_files({"max_entries": 300}):
            try:
                target = resolve_safe_read_path(self.project_root, rel)
                raw_text = target.read_text(encoding="utf-8", errors="replace")
                if target.suffix.lower() == ".md" and is_private_markdown(raw_text, rel):
                    continue
                for idx, line in enumerate(raw_text.splitlines(), 1):
                    if pat.search(line):
                        hits.append(f"{rel}:{idx}: {redact_secret_text(line, 180)}")
                        if len(hits) >= max_hits:
                            truncated = True
                            break
                if truncated:
                    break
            except Exception:
                continue
        body = "\n".join(hits) if hits else "(no matches)"
        if truncated:
            body += f"\n[TRUNCATED: stopped at {max_hits} hits]"
        return sanitize_untrusted_text(body, "search_code")

    def _run_git(self, git_args: list[str]) -> str:
        if not (self.project_root / ".git").exists():
            return "(not a git repository)"
        res = subprocess.run(
            ["git", "-C", str(self.project_root), *git_args],
            capture_output=True,
            text=True,
            timeout=10,
        )
        text = (res.stdout or res.stderr)[:12000]
        return sanitize_untrusted_text(text, "git")

    def _tool_git_diff(self, args: dict[str, Any]) -> str:
        rev = str(args.get("rev", "HEAD~1..HEAD"))
        if not re.match(r"^[A-Za-z0-9._/~^-]+$", rev):
            raise SandboxViolation(f"Invalid git revision spec: {rev}")
        return self._run_git(["diff", "--stat", rev]) + "\n" + self._run_git(["diff", "-U3", rev])

    def _tool_git_log(self, args: dict[str, Any]) -> str:
        limit = max(1, min(int(args.get("limit", 10)), 30))
        return self._run_git(["log", f"-n{limit}", "--oneline"])

    def _tool_read_test_results(self, args: dict[str, Any]) -> str:
        return self._tool_read_file({"path": args["path"], "start_line": 1, "end_line": 150})

    def _tool_read_linter_results(self, args: dict[str, Any]) -> str:
        return self._tool_read_file({"path": args["path"], "start_line": 1, "end_line": 150})

    def _tool_web_fetch(self, args: dict[str, Any]) -> str:
        import ipaddress
        import socket

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
                raise SandboxViolation(f"HTTP redirect blocked: {newurl}")

        url = str(args["url"])
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise SandboxViolation("Only HTTPS URLs with hostname are permitted")
        host = parsed.hostname.lower()
        if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
            raise SandboxViolation(f"Local/internal host blocked: {host}")
        allowed = set(self.security_cfg.get("allowed_web_domains", []))
        if host not in allowed:
            raise SandboxViolation(f"Domain not in allowlist: {host}")
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            for _fam, _type, _proto, _canon, sockaddr in infos:
                ip = ipaddress.ip_address(sockaddr[0])
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                    raise SandboxViolation(f"Private/loopback IP blocked: {ip}")
        except SandboxViolation:
            raise
        except Exception as exc:
            raise SandboxViolation(f"DNS check failed for {host}: {exc}") from exc
        max_bytes = int(self.security_cfg.get("web_fetch_max_bytes", 32768))
        opener = urllib.request.build_opener(_NoRedirect())
        req = urllib.request.Request(url, headers={"User-Agent": "V4-LocalWorker/1.0"})
        with opener.open(req, timeout=15) as resp:
            raw = resp.read(max_bytes).decode("utf-8", errors="replace")
        return sanitize_untrusted_text(raw, url)

    def _tool_structural_search(self, args: dict[str, Any]) -> str:
        hits = structural_search(self.project_root, str(args["pattern"]), args.get("lang"))
        return sanitize_untrusted_text(json.dumps(hits, ensure_ascii=False, separators=(",", ":")), "ast-grep")

    def _cache_key(self) -> str:
        return project_cache_key(self.project_root)

    def _tool_symbol_lookup(self, args: dict[str, Any]) -> str:
        cache_file = self.reports_dir.parent / "state" / f"sym_{self._cache_key()}.json"
        res = lookup_symbol(self.project_root, cache_file, str(args["symbol"]))
        return sanitize_untrusted_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), "symbol_lookup")

    def _tool_read_static_candidates(self, args: dict[str, Any]) -> str:
        cache_file = self.reports_dir.parent / "state" / f"static_{self._cache_key()}.json"
        res = scan_python_candidates(self.project_root, cache_file)
        return sanitize_untrusted_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), "ruff")

    def _tool_read_document(self, args: dict[str, Any]) -> str:
        rel = str(args["path"])
        doc_cache = self.reports_dir.parent / "state" / "doc_cache"
        res = extract_document(self.project_root, rel, cache_dir=doc_cache)
        full_md = str(res.get("markdown") or "")
        body = full_md[: self.max_tool_chars]
        self.record_observed(rel, 1, max(1, len(body.splitlines())))
        if len(full_md) > self.max_tool_chars:
            body += "\n[TRUNCATED]"
        return sanitize_untrusted_text(body, rel)

    def _tool_search_memory(self, args: dict[str, Any]) -> str:
        query = str(args["query"])
        limit = max(1, min(int(args.get("limit", 5)), 10))
        res = search_memory_passages(self.project_root, query, cache_dir=self.reports_dir.parent / "state", limit=limit)
        for h in res.get("hits", []):
            hit_path = h.get("file") or h.get("path")
            if hit_path:
                self.record_observed(str(hit_path), int(h.get("start_line") or 1), int(h.get("end_line") or 1))
        payload = {k: v for k, v in res.items() if k != "sync"}
        return sanitize_untrusted_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), "memory_index")

    def write_report(self, filename: str, payload: dict[str, Any]) -> Path:
        """Write a structured JSON report only inside the designated reports_dir."""
        target = resolve_safe_write_path(self.reports_dir, filename)
        target.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return target
