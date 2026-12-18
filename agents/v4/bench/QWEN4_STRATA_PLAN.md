# Qwen 4 + Strata Readiness & Controlled Migration Plan (Post-Dec 18)

**Status:** Experimental (`enabled: false` in `config/v4_config.json`; `keep_experimental_due_to_16gb_ram_margin_and_9.7_tok_s_decode` in `config/qwen4_strata_profile.json`).
**Reference Hardware Ceiling:** **16 GB RAM**, **6 GB VRAM laptop GPU** (adjust memory budgets for your hardware).

## 1. Installed Artifacts & Measured Baseline (`bench/results/v4_6_qwen4_vs_qwen35.json`)

- **Strata Runtime:** `v0.1.78` at `%LOCALAPPDATA%\Strata\` (`23.92 GB`, CLI in User `PATH`).
- **Model:** `qwen4-35b-a3b-compact` (`Compact strata_v1.2 q4_lite + PLE-Q4 + MTP`, `port 8080`, `--max-ctx 4096 --kv int8`, `qwen4_mtp_mode: on`).
- **Measured Comparison (10-case `eval_qwen4_strata.py`):**
  - **Strata Qwen4-35B-A3B:** `8/10` (`80%` accuracy), `9.7 tok/s` decode, `37.9 tok/s` prefill, `5,877 MB` peak VRAM, **`1,703 MB` min available RAM**, `69°C` max GPU, `204.29s` total.
  - **Ollama Qwen3.5-4B Q4_K_M:** `7/10` (`70%` accuracy), `61.5 tok/s` decode (`6.3x` faster), `5,602 MB` peak VRAM, **`4,208 MB` min available RAM**, `40.48s` total.

## 2. Non-Negotiable Hardware & Policy Guardrails

1. **Zero Simultaneous Residency:** Never hold Ollama (`~3.3 GB`) and Strata Qwen4 (`~10.7 GiB` Compact + `~10.7 GiB` PLE + `5.8 GB` VRAM) in memory at the same time on 16 GB RAM / 6 GB VRAM. Both share `single_concurrency_lock` (`max_concurrent=1`); unload Ollama before launching Strata and enforce `ram_reserve_mib >= 12000` / idle `>= 600s` for autonomous use.
2. **Observation Isolation:** Qwen 3.5 (`qwen3.5:4b-q4_K_M`) remains active and unmodified until `2026-12-18T10:06:41Z`. Do NOT mix Qwen 3.5 observation telemetry (`telemetry.jsonl`, `qwen_learning.jsonl`) with Qwen 4 runs.
3. **No Premature Removal:** Do NOT delete `qwen3.5:4b-q4_K_M` or Ollama until Qwen 4 passes every gate below.
4. **Strict Codex Quota Preservation:** Under Gemini Supervisor, Codex is NEVER invoked. Independent Qwen 4 verification uses deterministic tools (`pytest`, `ruff`, `memory_index`) + selective Gemini Neon sampling; Codex validation may run ONLY in a separate user-selected Codex Supervisor session.

## 3. Post-Dec 18 Validation & Qwen 3.5 Replacement Gates

1. **Targeted Context & Tooling Alignment:** Feed Qwen 4 only targeted `context_pack.py` + SQLite FTS5 `memory_index.py` slices (`4096` ctx safe; avoid full-file dumps).
2. **Replay Qwen 3.5 Session-1 Failures (`s1-01`..`s1-12`):** Test Qwen 4 on `sample_module.py:203-204` (FP avoidance), `load_and_validate_config` (`s1-12` 5/5 FP avoidance), `PREFERENCES.md` policy preservation (`s1-08`), `R11` semicolon CSV + date checks (`s1-06`), and `sample-project` extraction (`s1-10`).
3. **Replacement Acceptance Criteria:**
   - Higher verified accuracy AND lower FP rate than Qwen 3.5 on Session-1 replay + holdout suite.
   - `>= 2,048 MB` minimum free RAM sustained with active Windows desktop apps (no OS freeze/swap thrashing).
   - Acceptable end-to-end task latency (`9.7 tok/s` requires tight output budgets `<= 512-768` tok and strict `DETERMINISTIC`-first routing).
   - `100%` JSON schema validity + tool-calling reliability.
4. **Controlled Cutover (Only If All Gates Pass):** Archive Qwen 3.5 profile baseline, switch `v4_config.json` `provider` to `strata` with `unload_ollama_model` guard, keep `qwen3.5:4b-q4_K_M` for 1 week rollback safety, then `ollama rm qwen3.5:4b-q4_K_M` after clean verification.
