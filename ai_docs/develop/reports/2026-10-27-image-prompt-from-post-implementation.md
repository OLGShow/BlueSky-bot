# Report: Image Prompt from Post Text + Cleaner Visual Style

**Date:** 2026-10-27  
**Orchestration:** `orch-2026-10-27-19-29-image-prompt`  
**Plan:** [2026-10-27-image-prompt-from-post.md](../plans/2026-10-27-image-prompt-from-post.md)  
**Status:** ✅ Completed  
**Feature:** [image-prompt-from-post.md](../features/image-prompt-from-post.md)

## Summary

Visual prompts for image posts now come from the finished `post_text` (not topic stubs), and the image meta-prompt prefers muted editorial photography / minimal flat vector with bans on text, neon, oil-paint swirls, and abstract vortex. Hermetic tests 14/14; deployed to `192.168.2.6` with SHA256 match and service smoke OK.

## What Was Built

### IMG-001 — Prompt from `post_text`

- `ImagePostHelper.create` (`app/strategies/image_post.py`) calls `ImagePromptPort.create_prompt` with `post_text` when non-empty; falls back to caller stub `image_prompt_text` otherwise.
- Alt text: `Illustration for post: …` derived from post text (stub only if post empty).
- Docstring clarify on image-prompt port inventory in `app/strategies/ports.py`.
- Call-site signatures (viral / dynamic / ThemePostHelper) unchanged.

### IMG-002 — Style contract rewrite

- `create_image_prompt_from_text` in `app/bluesky_bot_v2.py` rewritten:
  - Desired Style: clean editorial photography **or** minimal flat vector; muted natural colors; sharp subject; simple composition.
  - Explicit bans: text/letters/logos/UI; neon / psychedelic gradients / oil-paint swirls / abstract vortex.
  - New muted editorial fallback string (no abstract/vibrant neon).
- Model / `quality=low` / `.env` untouched; `bot_config.json` `image_generation_prompts` still unused (follow-up).

### IMG-003 — Hermetic tests

- Extended `tests/test_image_post_helper_strat004.py`: prompt wiring (`post_text` vs stub), empty-post fallback, alt derivation, style-string source contract.
- Result: **14/14 OK** (no network / atproto).

### IMG-004 — Opt mirror + deploy-verify

- Local mirrors under `opt/bluesky-bot/` for the three modules.
- Host `192.168.2.6`, unit `bluesky-bot`, cwd `/opt/bluesky-bot`:
  - SHA256 matched: `image_post.py`, `ports.py`, `bluesky_bot_v2.py`
  - `systemctl` active; Main PID **470472**
  - Journal: no Traceback in verify window; import/style smoke OK

## Completed Tasks

1. ✅ **IMG-001:** Derive image prompt from `post_text` in `ImagePostHelper` (~19:32–19:40)
   - Files: `app/strategies/image_post.py`, `app/strategies/ports.py`
2. ✅ **IMG-002:** Rewrite Desired Style, fallback, and no-text rules (~19:32–19:40)
   - Files: `app/bluesky_bot_v2.py`
3. ✅ **IMG-003:** Hermetic tests for prompt wiring and style contract (~19:35–19:42)
   - Files: `tests/test_image_post_helper_strat004.py` — 14/14 OK
4. ✅ **IMG-004:** Optional opt sync + deploy-verify (~19:42–19:45)
   - Files: `opt/bluesky-bot/strategies/image_post.py`, `ports.py`, `bluesky_bot_v2.py` + host deploy

## Technical Decisions

- Keep STRAT-004 / ADR-001 path: behavior change inside `ImagePostHelper` + bot meta-prompt only.
- Composition root unchanged: `CallableImagePrompt(self.create_image_prompt_from_text)`.
- Leave viral/dynamic/theme stub args as API-compat dead inputs when `post_text` exists (blast-radius control).
- Config-driven styles (`image_generation_prompts`) deferred — still old neon copy in config; not wired this pass.

## Metrics

| Metric | Value |
|--------|-------|
| Tasks | **4/4** completed (IMG-004 optional, executed) |
| Unittest (suite) | **14/14** OK |
| Files touched (SoT) | 3 app modules + 1 test + 3 opt mirrors |
| Deploy host | `192.168.2.6` — active, PID 470472, SHA match |
| Total wall time | ~16 min (19:29–19:45) |
| Git commit | None in-orch |

## Known Issues / Follow-ups

- Wire `bot_config.json` → `image_generation_prompts` to the **new** muted style (out of scope here).
- Optional cleanup: stop passing unused topic stubs at viral/dynamic/theme call sites.
- Image model `quality=low` softness remains out of scope.

## Related Documentation

- Plan: [2026-10-27-image-prompt-from-post.md](../plans/2026-10-27-image-prompt-from-post.md)
- Feature: [image-prompt-from-post.md](../features/image-prompt-from-post.md)
- Prior STRAT-004 context: [2026-10-19-strat-families-http-retry-implementation.md](./2026-10-19-strat-families-http-retry-implementation.md)
- Workspace (active at report time): `.cursor/workspace/active/orch-2026-10-27-19-29-image-prompt/`

## Next Steps

- Parent archives workspace after this report.
- Later: config-driven style + stub-arg cleanup if product wants per-type prompts.
