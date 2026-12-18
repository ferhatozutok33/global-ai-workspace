# V4 Local Inference Optimization Ledger

Hardware (Reference Baseline): Windows 11, 6 GB VRAM laptop GPU (~336 GB/s theoretical DRAM BW), 6-core mobile CPU, 16 GB RAM.
Backend: Ollama 0.40.21 (`llama.cpp`), `qwen3.5:4b-q4_K_M` (4.2B hybrid GDN + 8 attention layers, `flash_attn=auto->enabled`, KV `f16` = 256 MiB @ 8K, `CUDA0=2515 MiB`, `CUDA_Host=497 MiB`, 33/33 layers GPU).
Theoretical decode ceiling: ~118 tok/s ideal BW; ~65–80 tok/s practical laptop ceiling (with host embedding/projector + 95 W limit).

## Baseline (`743fe05` — `results/baseline_743fe05.json`)
- Cold load: `load_s=11.374s`, `wall_s=16.151s`, `ttft_s=14.277s`
- Warm median (N=6, 1634 prompt tok): `prefill=2175.50 tok/s`, `decode=59.94 tok/s`, `ttft=2.931s`, `peak_vram=5570 MiB`, `temp=65.78°C`, `power=79.71 W`
- Task suite (6 cases): `5/6 passed` (`tp=1, fn=1, tn=2, fp=0`, `recall=0.50`, `precision=1.0`, `long_context=1.0`), `total_latency=121.20s`, `total_tokens=22,313`, `sample_pilot=48.47s` (includes ~10s 16K→8K reload).

## Experiments (`results/experiments_engine.json`, `results/optimized_v4_*.json`)
1. **Exp 1 — Context Tiers & Reload Penalty (`4K` vs `8K` vs `16K`):**
   - Warm decode: `4K=58.84`, `8K=58.02–58.53`, `16K=57.27` tok/s (<1% 4K vs 8K diff; ~128 MiB VRAM diff).
   - Context-switch reload cost: `8K→4K = 10.244s`, `4K→16K = 9.404s`, `16K→8K = 9.431s`.
   - **Verdict: KEEP 8K unified default + GROUP scheduler tasks by `context_size` to avoid 9–10s reloads.**
2. **Exp 2 — `num_batch` (`512` vs `1024` vs `2048`):**
   - Isolated microbench showed `2048` prefill `2343 tok/s`, BUT full cold+task validation (`optimized_v4_2.json`) spilled 6 GB VRAM (`3.5 GB / 5677 MiB`) causing `prefill` to crash `2175 → 1256 tok/s` and `decode` `59.94 → 54.17 tok/s`.
   - **Verdict: REJECTED (`num_batch=2048` reverted to Ollama default).**
3. **Exp 3 — `num_thread` (`4` vs `8` vs `12`):**
   - All within ±3% noise (`58.50 / 58.93 / 58.16 tok/s`) and overriding triggers 9.4s reload.
   - **Verdict: REJECTED (keep Ollama default `8`).**
4. **Exp 4 — Controlled `thinking=true` vs `thinking=false` on subtle bug:**
   - `think=false`: 69 tok, valid answer. `think=true`: hit 512-token cap inside `<think>`, `text_len=0`, `10.73s`.
   - **Verdict: REJECTED (keep `think=false` default).**
5. **Exp 5 — Worker Prompt & Tool Efficiency (`v4_2`, `v4_3`, `v4_4`, `v4_5`):**
   - `v4_2`: Verbose schema hint in system prompt triggered 5–6 extra tool calls (**REJECTED**); general defect checklist in `bug_hunter.json` raised recall `0.50 → 1.00` (**KEPT**).
   - `v4_3`: Forced `READY` stop-signal + 6000-char read cap broke `pos1` and `long_context` (**REJECTED**).
   - `v4_4`: Restored 16,000-char cap + concise assistant summary before JSON (`384` tool-step cap) → `precision=1.0`, `recall=1.0`, `sample_pilot=32.23s` (-33.5% vs baseline 48.47s); `"read directly"` hint steered away from `search_code` on `long_context` (**FIXED in `v4_5`**).
   - `v4_5`: Deterministic omission of `git_diff`/`git_log` schemas on non-git projects + `search_code` guidance for large files + per-task read cache + single-wrapper search framing + overflow detection + scheduler context grouping.
     - **Same-order (`optimized_v4_5_same_order.json`):** `6/6 passed` (`recall: 0.50→1.00`, `precision: 1.00`, `FP: 0`, `long_context: 1.00`), `total_latency=123.89s`, `useful_tasks/min=2.91` (+17.3%), `useful_work/s=0.0484` (+17.2%), `peak_vram=5023 MiB`.
     - **Context-grouped (`optimized_v4_5_grouped.json`):** `6/6 passed`, `total_latency=110.47s` (-8.9% vs baseline, -10.8% vs ungrouped), **`real_project_pilot=26.28s`** (-45.8% vs baseline 48.47s, -31.4% vs historical warm 38.30s), `useful_tasks/min=3.26` (+31.5%), `useful_work/s=0.0543` (+31.5%), `peak_vram=5283 MiB`.
     - **Verdict: ACCEPTED (V4.2 final configuration).**
