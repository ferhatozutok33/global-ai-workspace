# 3D Motion & Video Studio Playbook (Provider-Agnostic)

On-demand canonical reference for **Gemini (Antigravity)**, **Codex (opt-in only)**, and **Claude Code (future plug-and-play)**. Load ONLY for 3D, Blender, Three.js, Remotion, HyperFrames, or motion-design production.

> External benchmarks, view counts, and API prices from social guides (e.g. Opus 5.6 / 3D Builds / Unreal 5.9 posts) are treated as **reported claims**, not locally verified facts. Local tool versions below are verified on this machine.

## 1. 20-Repo Triage (Policy-Safe, No Bloat)

| Status | Repo / Tool | Role & Local Location / Rule |
|---|---|---|
| **Installed & Ready** | `Three.js` (`0.187.0` / r187) | `~/.agents/tools/creative-studio/remotion-base` (browser/WebGL/WebGPU 3D) |
| **Installed & Ready** | `Remotion` (`4.0.549`) + `React Three Fiber` (`9.8.2`) | `~/.agents/tools/creative-studio/remotion-base` (`@remotion/three`, source-available) |
| **Installed & Ready** | `Blender 5.2.3 LTS` | `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe` + `tools/blender-pilot/blender_pilot.py` |
| **Installed & Ready** | `FFmpeg / FFprobe 9.1` | On `PATH`; encode, mux, contact sheets, loudness, frame checks |
| **Installed & Ready** | `Playwright CLI` (`0.1.25`) | `~/.agents/tools/playwright-cli/` (isolated Node; headless Chromium capture) |
| **Installed & Ready (On-Demand CLI)** | `Sculta` (`0.5.1`, `GPL-3.0-or-later`) | `~/.agents/tools/sculta/0.5.1/sculta.exe` (`PATH`/global MCP unchanged; `sculta-mcp.exe` passive). Fast headless CSG/CAD mesh builder, `assert`/`lint`, 20-format converter (`.glb`/`.step`/`.3mf`/`.usdz`/`.svg`/`.dxf`), and software PNG previews — feed `.glb` into Blender/Three.js/Remotion for PBR, rigging, animation, and video render. |
| **Installed (transitive)** | `Rapier` (`@dimforge/rapier3d-compat`) | Present inside `remotion-base/node_modules/@dimforge`; declare explicitly in project `package.json` if used directly |
| **Project-Scoped On-Demand** | `HyperFrames` (`0.10.56`, Apache-2.0) | Pure HTML/CSS/JS/GSAP → MP4; local Chrome + FFmpeg, telemetry off, no global install |
| **Project-Scoped On-Demand** | `Motion` (`motion/react`), `ManimCE` (py3.12/3.13 venv), `Lottie` (existing AE JSON only) | See [tool-selection-and-styles.md](tool-selection-and-styles.md) |
| **Project-Scoped On-Demand** | `Theatre.js` | Visual camera/keyframe timeline for web 3D; only when interactive curve authoring is needed |
| **Project-Scoped On-Demand** | `LYGIA` | Reusable GLSL/WGSL shader blocks; vendor ONLY needed shader files (never clone whole repo) |
| **Project-Scoped On-Demand** | `Tone.js` | Procedural Web Audio / UI SFX synced to `timing.json`; alternative: zero-dep Python `numpy` (`score.py`) |
| **Project-Scoped On-Demand** | `CadQuery` | Python parametric CAD → STEP/STL; install in isolated py3.12/3.13 venv ONLY when parametric CAD is required (not global py3.14) |
| **Project-Scoped On-Demand** | `Motion Canvas` | TypeScript animated explainer with live preview; skip if Remotion/HyperFrames already covers the shot |
| **Project-Scoped On-Demand** | `Lenis` | Smooth scroll momentum for interactive web pages only; skip for rendered video |
| **Approval Required (Not Installed)** | `Blender MCP` (`ahujasid/mcp-for-blender`) | Only add **project-scoped** with user approval when interactive Blender GUI loop is needed; default stays headless CLI (`--factory-startup --python-exit-code 1`) |
| **Skip (Hardware / Redundancy)** | `MMAudio` | Heavy local video-to-audio ML model; incompatible with 6 GB VRAM / minimal-resource policy without explicit approval |
| **Skip (Redundancy)** | `Anime.js` v4 | Overlaps CSS + `motion` in React projects; no built-in `prefers-reduced-motion` |
| **Skip (Global Bloat)** | `Anthropic Skills` (`anthropics/skills`) | Do NOT install globally; `~/.agents/skills/` already provides progressive-disclosure cross-provider skills |
| **Skip (Global Bloat)** | `Remotion Skills` (`remotion-dev/skills`, source-available) | Do NOT install globally (>100 files); reference specific topic pages on demand (`transparent-videos`, `motion-blur`, `captions`, `maps`) |

### Extended 3D Character, Geometry & Engine Catalog (Project-Scoped On-Demand)

| Status | Repo (License) | Role & Guardrails |
|---|---|---|
| **High-Value Project-Scoped** | `elalish/manifold` (`Apache-2.0`) | Guaranteed-manifold 3D CSG / Booleans (`manifold3d` Python / `manifold-3d` WASM); prevents broken meshes in procedural CAD, 3D print, Three.js & Blender pipelines |
| **Character Asset Tools** | `azakhary/humanoit` (`MIT`) · `kevintngo/handcraft` (`MIT`) | Browser 3D character/face/garment editor (`humanoit`) + 64 60 fps hand animations for Blender/glTF/Unreal (`handcraft`); avoids hand-coding faces/hands in raw scripts |
| **Niche Character / Hair** | `vibegameengine/mesh-2-hair` (`MIT`) · `directed-games/charbaby` (`MIT`) | Mesh-to-strand hair conversion (`mesh-2-hair`); local image-to-3D character (`charbaby` — verify 6 GB VRAM headroom before running locally) |
| **Gaussian Splats / State UI / C 3D** | `playcanvas/supersplat` (`MIT`) · `rive-app/rive-wasm` (`MIT`) · `raysan5/raylib` (`Zlib`) | `.ply`/`.splat` 3DGS editor (`supersplat`); interactive `.riv` state-machine UI/game runtime (`rive-wasm`); minimal native C/C++ 3D/game core (`raylib`) |
| **Skip Default / Heavy GPU** | `Genesis-Embodied-AI/genesis-world` (`Apache-2.0`) | Heavy PyTorch/CUDA 4D physics/robotics engine; skip for routine creative work on 6 GB VRAM (isolated venv + user approval only if robotics/fluid sim is explicitly needed) |
| **Motion-Studio Triage (On-Demand / Skipped)** | `three.quarks` (`MIT`) · `meshoptimizer` (`MIT`) · `three-gpu-pathtracer` (`MIT`) · `CesiumJS` (`Apache-2.0`) | Project-scoped candidates for particles, glTF optimization (`gltfpack`), WebGPU pathtracing (unstable), and real-map tiles (separate map terms/credit). **License/HW traps:** `LYGIA` is `Prosperity 3.0.0` (noncommercial); `GSAP` uses its own free license; skip `chongdashu/unreal-mcp` (no license file, stale April 2025), `UniRig` (needs 8 GB+ VRAM / Linux bash), and full `Infinigen` scenes (Linux/Mac; Windows single-object experimental). |

## 2. Engine Selection & Verified Breaking Rules

Pick **one engine** and state **real-time 60 fps** or **offline render** before writing scene code:

- **Blender 5.2.3 LTS (headless):**
  - Always pass `--background --factory-startup --disable-autoexec --python-exit-code 1 --python <script>` (without `--python-exit-code 1`, crashes exit `0`).
  - `action.fcurves.new(...)` is removed → use **slotted action channelbags** and bind `animation_data.action_slot`.
  - Use `engine = 'BLENDER_EEVEE'` (not `'BLENDER_EEVEE_NEXT'`).
  - Principled BSDF sockets: `"Emission Color"` and `"Specular IOR Level"` (not `"Emission"` / `"Specular"`).
  - Compositor: `scene.compositing_node_group` (not `scene.node_tree`).
  - Preview with EEVEE / low samples first on 6 GB VRAM before Cycles.
- **Three.js `r187` (`0.187.0`):**
  - Use `THREE.Timer` (not deprecated `THREE.Clock`).
  - Use `PCFShadowMap` (not deprecated `PCFSoftShadowMap`).
  - WebGPU: call `await renderer.init()` before the first render.
- **FFmpeg 9.1:**
  - Always pass `-nostdin` in agent/batch commands (prevents hang waiting for keypress).
  - Tag outputs with `bt709` color metadata so brand colors stay consistent across displays/phones.
  - Screen recordings: locate exact click frames with FFmpeg before animating zooms (recordings lag taps).

## 3. One Clock (`timing.json`) & Seek Contract

- **Seek Contract:** `renderAt(t)` draws frame `t` from `t` alone. No `Date.now()`, timers, CSS transitions, or unseeded `random`. Reset canvas state every frame; use flat keys on holds.
- **Determinism test:** Render frame `N` twice in a fresh page/process — pixels must match.
- **Single source of truth:** One `timing.json` drives picture, UI, and sound (see `templates/timing.template.json`). Never maintain hand-synced parallel lists.
- **Frame 1 is the hook:** Lit, moving, readable muted on a phone. Never fade in from black.
- **Look-before-render order:**
  1. Clay/wire stills at every beat.
  2. One beat frame with 3 lighting setups side by side.
  3. Contact sheet: every beat + ±3 frames around cuts.
  4. Full render only after the contact sheet is clean.
- **Code-driven audio (`score.py`, `numpy`):** Hit peak `0` to `+1` frame after contact (never before); trim 80–120 ms leading silence on stock clicks; low body (<80 Hz) + short high click on impacts; duck music 8–10 dB (0.2 s recovery); master `-14 LUFS`, true peak `< -1 dBTP`; export `audio/spectrogram.png` for visual review.

## 4. Facts vs Choices, Visual Pass & Checking Budget

- **Facts (`ref/`):** Logos, handles, copy, screenshots, brand hex codes. Never draw stand-ins; if a fact is missing, stop and list it.
- **Choices (agent-owned):** Camera, pacing, transitions, staging, props.
- **Look pass:** Add *"Make visuals look better."* only on look-dev / final polish passes, **not** on timing drafts (higher token cost).
- **Material over light:** Fix brand color drift in the material albedo, not by tinting the key light.
- **Motion blur safety:** Never park hidden objects at the world origin with motion blur enabled (causes origin streaks).
- **Checking budget:** Run checks for what you changed once; full QA once at the end. Stop and report if the same check fails 3 times.

## 5. 7-Role Studio Split (Cross-Provider Mapping)

Two agents never edit the same file. The builder never grades their own work.

| Role | Effort | `OWNS` / `MUST NOT TOUCH` | Gemini (Antigravity) | Codex *(Strict Opt-In)* | Claude *(Future Adapter)* |
|---|---|---|---|---|---|
| `director` | `high` | `brief.md`, `DONE.md`, `timing.json` / no scene code | Neon High | Opt-in High | `opus` (`high`) |
| `animator` | `medium` | `motion.js` / `rig.py` / no light or audio | Helium Medium | Opt-in Medium | `opus` (`medium`) |
| `3d-artist` | `medium` | `models/`, `scene.py` / no render or audio | Helium Medium | Opt-in Medium | `opus` (`medium`) |
| `camera-light` | `medium` | `lighting.js` / `lookdev.py` / no timing or motion | Helium Medium | Opt-in Medium | `opus` (`medium`) |
| `sound` | `low` | `score.py`, `audio/` / no picture | Helium Low/Medium | Opt-in Low | `sonnet`/`opus` (`low`) |
| `editor` | `low` | `render.py`, `mux.py`, `out/` / no scene logic | Helium Low/Medium | Opt-in Low | `sonnet`/`opus` (`low`) |
| `reviewer` | `high` | `reviews/`, QA runs / never modifies the film | Neon High (+ DeepSeek code review) | Opt-in High *(or Astra High visual exception per `AGENTS.md`)* | `opus` (`high`) |

Ready-to-copy project templates live at `~/.agents/tools/creative-studio/templates/` (`STUDIO_BRIEF.md`, `DONE.template.md`, `timing.template.json`, `stage.html`, `claude-agents/*.md`).

## 6. Deterministic QA Instruments & Blind A/B Review

Zero extra Python dependencies (`numpy` + `Pillow` for image checks; stdlib only for `motion_check.py`):

- **Brand color probe:** `python ~/.agents/tools/creative-studio/qa/probe.py <still.png> --target <HEX> [--box x0 y0 x1 y1] [--hue-tol 14] [--max-delta 0.12]`
- **Loop seam check:** `python ~/.agents/tools/creative-studio/qa/seam_check.py <frames_dir> [--pattern "*.png"]`
- **Motion snap / slide / loop check (`MIT`, from `motion-studio`):** `python ~/.agents/tools/creative-studio/qa/motion_check.py <probe.json> [--snap 0.25] [--slide 0.01] [--size 1.0] [--loop]`
- **Look-dev defect checklist:** [fake-list.md](fake-list.md) (light → contact → scale → material → camera → effects).
- **Contact sheet (FFmpeg):** `ffmpeg -nostdin -y -i <input.mp4> -vf "fps=1,scale=480:-1,tile=4x3" -frames:v 1 <contact_sheet.png>`
- **Blind A/B rule:** Fresh reviewer inspects `r2` vs `r1` without reading builder notes first. Report only top 3 defects (`frame | observed issue | observed or inferred | smallest fix`). Keep `r2` only if it clearly beats `r1`; otherwise roll back.
- **Red-pen markup:** Circle a defect in red on a rendered still (`markup_r2.png`) and instruct the agent to modify **only** the marked area into `out/r2/`.
- **Bounded run walls:** Own git branch, preview servers bound to `127.0.0.1`, never stop processes you did not start, never delete files you did not create.
- **Post-film debrief (3 in, 2 out):** Log top time waste, at most 3 new rules/lessons (via `Visual_Lesson_Note.md`), 1 new check if repeatable, and remove 2 redundant/unused lines from project brief.
