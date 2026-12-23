---
name: creative-video-production
description: "Creative Studio visual/video/animation/UI/3D/game production loop & QA. Load ONLY for creative, visual, animation, or UI tasks."
---

# Creative Studio — Visual, Video & Animation Loop

On-demand, project-scoped skill for visual direction, storyboarding, asset consistency, audio/editing, visual QA, and preference learning.

## 1. Roles & Tools
- **Policy:** Supervisor selection, GPT/Codex Opt-In, the single `Astra High` creative exception, and zero-paid-fallback rules live verbatim in `AGENTS.md`. Neon High supports concept/storyboard/visual QA; Helium handles scripts, assets, edits, and checks (`Medium` routine, `High` complex).
- **Local Tools:** `Qwen` (read-only text/audit), `Blender 5.2.3 LTS`, `FFmpeg 9.1`, `Remotion 4` (`remotion-base`, React/TSX & 3D), `HyperFrames 0.10.56` (HTML/CSS/JS → MP4), `Python`.
- **Optional `gemini-api` CLI:** Offline/gated (BLOCKED until explicit user key + network isolation); details in [tool-selection-and-styles.md](references/tool-selection-and-styles.md).

## 2. Production & Visual QA Loop
1. **Brief:** Define goal, audience, and surface (UI/web/mobile/video/ad/thumbnail/3D/game/presentation; video: 3s hook, aspect ratio, duration, beat sheet).
2. **Targeted Memory:** Query on-demand canonical FTS5 lessons (`v4ctl lesson-search --root ~/.agents/memory --query "<alan>" --type visual_lesson --category <kat> --project <proje>`). Only `active`, `verified: true`, non-private, scope-matched lessons (`<=2200` chars).
3. **Tool Choice & Playbooks:** Native CSS/SVG first; **HyperFrames** for pure HTML/JS → MP4; **Remotion** for React/TSX & 3D video; **Blender** for photorealistic 3D. Open [tool-selection-and-styles.md](references/tool-selection-and-styles.md) for library/`cpp-3d-styles` rules and [studio-3d-motion-playbook.md](references/studio-3d-motion-playbook.md) for 3D/motion QA (`timing.json`, `qa/probe.py`, `qa/seam_check.py`).
4. **Draft First, Inspect Real Output (Mandatory):** Render low-res previews before final renders. Never verify visual quality from code/logs alone — inspect real rendered images/screenshots across composition, typography, contrast, legibility, accessibility (`prefers-reduced-motion`), mobile/desktop viewports, 3D angles/lighting, and FFmpeg video/audio sync.
5. **Log Lessons:** Follow [project-memory](../project-memory/SKILL.md) (`Visual_Lesson_Note.md`): separate **User Preference**, **Agent Critique**, and **Measured Performance** with exact version/path/license; never duplicate binaries or auto-promote project choices to global `PREFERENCES.md`.

## 3. Resource Discipline (6 GB VRAM / 16 GB RAM)
- Simple visual tasks: skip extra variants, extra workers, and multi-round reviews.
- Keep local renders bounded (EEVEE/preview samples first); never install heavy local video diffusion, global animation packages, or daemons without user approval. Respect third-party licenses.
