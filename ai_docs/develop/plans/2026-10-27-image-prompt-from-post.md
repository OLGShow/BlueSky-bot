# Plan: Image prompt from post text + cleaner visual style

**Created:** 2026-10-27 19:29  
**Orchestration:** orch-2026-10-27-19-29-image-prompt  
**Status:** ✅ Completed  
**Goal:** Make AI images match the finished post and stop looking like oversaturated neon / abstract “AI oil paint” slop.  
**Total Tasks:** 4  
**Priority:** High  
**Estimated Time:** ~2–3 hours (+ deploy optional)

## Goal

Visual prompts must be derived from the **finished `post_text`**, not from topic stubs (`controversial opinion about…`, theme name, etc.). Style guidance must prefer **clean editorial photography** or **minimal flat vector**, muted natural colors, sharp subject — with **no text/letters/logos/UI** and **no psychedelic neon / oil-paint swirls / abstract vortex**.

## Non-goals

- Do **not** wire unused `bot_config.json` → `image_generation_prompts` in this pass (still old neon aesthetics; leave for a later config-driven style task).
- Do **not** change OpenRouter model / `quality=low` / `.env` secrets.
- Do **not** commit `.env` or secrets.
- Prefer **code + tests first**; deploy is a final optional task only.

## Context (diagnosed)

1. Style hardcoded in `app/bluesky_bot_v2.py` → `create_image_prompt_from_text()` (`Desired Style` + fallback).
2. `ImagePostHelper.create()` (`app/strategies/image_post.py`, STRAT-004) builds visual prompt from caller stub `image_prompt_text`, **not** from `structured_content["post_text"]`.
3. Call sites (viral / dynamic / ThemePostHelper) pass topic-like stubs — keep signatures for compat; helper should ignore stub for prompt when `post_text` is present.

## Tasks Overview

1. **IMG-001** → Derive image prompt from `post_text` in `ImagePostHelper`  
2. **IMG-002** → Rewrite Desired Style, fallback, and no-text rules  
3. **IMG-003** → Hermetic tests (helper wiring + style contract)  
4. **IMG-004** → Optional: sync `opt/` mirror + deploy-verify on host  

## Dependencies Graph

```
IMG-001 ──┬──► IMG-003 ──► IMG-004 (optional)
IMG-002 ──┘
```

IMG-001 and IMG-002 can run in parallel (different files). IMG-003 after both. IMG-004 last, only when code+tests are green.

## Progress (updated by orchestrator)

- ✅ IMG-001: Derive prompt from post_text (Completed)
- ✅ IMG-002: Rewrite visual style + no-text rules (Completed)
- ✅ IMG-003: Hermetic tests (Completed) — 14/14 unittest OK
- ✅ IMG-004: Optional opt sync + deploy-verify (Completed) — host SHA match, active, smoke OK

---

## Task Details

### IMG-001: Derive image prompt from generated `post_text`

- **Priority:** Critical  
- **Complexity:** Simple  
- **Est. time:** ~30–45 min  
- **Dependencies:** None  
- **Files:**
  - `app/strategies/image_post.py` (`ImagePostHelper.create`)
  - Optionally clarify docstring in `app/strategies/ports.py` (ImagePromptPort / inventory: “from post text”, not “from topic”)
- **Approach (minimal, STRAT-004 parity):**
  1. After `structured_content` is loaded and `post_text` is known, call  
     `await self._ports.image_prompt.create_prompt(post_text)`  
     (or a short truncation of `post_text` if length is a concern — prefer full `post_text` unless existing LLM limits require a cap).
  2. Keep parameter `image_prompt_text` for API compatibility with viral/dynamic/ThemePostHelper call sites; use it **only** as fallback when `post_text` is empty/whitespace.
  3. Update `image_alt_text` to summarize from `post_text` (not the stub), e.g. truncate `post_text` for alt; drop “Арт-иллюстрация…” if it implies neon art — prefer neutral wording (“Illustration for post: …”).
  4. Do **not** change ThemePostHelper / viral / dynamic call signatures unless required.
- **Acceptance criteria:**
  - [ ] Happy path: `ImagePromptPort.create_prompt` receives `post_text` (not topic stub) when structured content has text.
  - [ ] Empty `post_text` → falls back to `image_prompt_text` for prompt input.
  - [ ] Alt text derived from post text (or neutral wording), not from topic stub when post exists.
  - [ ] No new imports of `bluesky_bot_v2` into `strategies/`.
  - [ ] Call sites still compile/run without signature break.

### IMG-002: Rewrite Desired Style + fallback + no-text rules

- **Priority:** Critical  
- **Complexity:** Simple  
- **Est. time:** ~30–45 min  
- **Dependencies:** None (parallel with IMG-001)  
- **Files:**
  - `app/bluesky_bot_v2.py` → `create_image_prompt_from_text()`
- **Approach:**
  1. Replace meta-prompt instructions so the LLM that builds the visual prompt:
     - Extracts concrete subject / setting / mood from the **post text**.
     - Chooses **one** of: clean editorial photography **or** minimal flat vector illustration.
     - Uses **muted, natural color palette**; sharp, readable subject; simple composition.
  2. Explicit **negative** constraints in the meta-prompt (and reinforced in Desired Style):
     - NO text, letters, watermarks, logos, UI, captions, or typography in the image.
     - NO psychedelic neon, oversaturated gradients, abstract vortex, oil-paint swirls, glitter/glow slop.
  3. Replace example to match new style (editorial/flat, muted).
  4. Replace fallback string (currently `Abstract digital art, vibrant colors…`) with a muted editorial/flat fallback that still forbids text/neon.
  5. Keep method signature and `pollinations_ai.generate_content(..., model_key='powerful')` wiring unchanged.
- **Acceptance criteria:**
  - [ ] Source no longer contains Desired Style: `Digital art, vibrant colors, slightly abstract, emotional.`
  - [ ] Fallback is not abstract/vibrant neon-style.
  - [ ] Meta-prompt explicitly forbids text/letters/logos/UI and neon/oil-paint/vortex aesthetics.
  - [ ] Meta-prompt still asks for a short English visual prompt suitable for image gen.
  - [ ] No `.env` / secrets touched.

### IMG-003: Hermetic tests

- **Priority:** High  
- **Complexity:** Moderate  
- **Est. time:** ~45–60 min  
- **Dependencies:** IMG-001, IMG-002  
- **Files:**
  - `tests/test_image_post_helper_strat004.py` (extend)
  - Optionally small focused test for style/fallback strings (e.g. assert constants / source contract, or thin pure helper if extracted — prefer extend existing test file over new heavy bot tests)
- **Approach:**
  1. Add test: FakeImagePrompt `.calls` contain `STRUCTURED["post_text"]`, **not** the stub passed as `image_prompt_text`.
  2. Add test: when `post_text` is `""`, prompt input falls back to stub.
  3. Assert alt_text uses post-derived content when image path succeeds.
  4. Lightweight contract check that `create_image_prompt_from_text` source (or extracted constants) includes new style keywords / excludes old Desired Style + old fallback (same pattern as existing AST import guard — keep hermetic, no network).
  5. Run: `python -m unittest tests.test_image_post_helper_strat004` (and any new test module).
- **Acceptance criteria:**
  - [ ] New/updated tests pass hermetically (no network / atproto / live bot).
  - [ ] Regression covered: prompt input = post_text on happy path.
  - [ ] Old style string and old fallback are asserted absent (or new style present).
  - [ ] Existing STRAT-004 cases still pass.

### IMG-004: Optional — sync `opt/` mirror + deploy-verify

- **Priority:** Low (optional, last)  
- **Complexity:** Moderate  
- **Est. time:** ~30–45 min  
- **Dependencies:** IMG-003 (all green)  
- **Files / host:**
  - Local SoT: `app/strategies/image_post.py`, `app/bluesky_bot_v2.py` (+ tests stay local)
  - Mirror if used: `opt/bluesky-bot/...`
  - Host: `192.168.2.6`, unit `bluesky-bot`, cwd `/opt/bluesky-bot`
- **Approach:** Only if parent/user requests deploy after code lands. Follow `.cursor/rules/deploy-verify.mdc`:
  1. Sync touched modules SoT → host (and local `opt/` if that is the project’s deploy staging).
  2. SHA256 local ↔ `/opt/bluesky-bot/<file>` for every touched module.
  3. Config both paths only if config changed (this plan should **not** require config change).
  4. `systemctl restart bluesky-bot`; active + PID etime ≥ file mtime; no Traceback in recent journal.
  5. Smoke: import / assert new style strings present on host `bluesky_bot_v2.py`.
- **Acceptance criteria:**
  - [ ] Skipped if deploy not requested — mark task cancelled/skipped in progress, not failed.
  - [ ] If executed: hash table local vs remote matches for touched files; service active; no Traceback; wiring smoke OK.
  - [ ] Never claim OK from scp alone; never commit secrets.

---

## Architecture Decisions

- **Keep STRAT-004 / ADR-001:** change behavior inside `ImagePostHelper` + bot meta-prompt; do not invent a parallel image path.
- **Composition root unchanged:** still `CallableImagePrompt(self.create_image_prompt_from_text)`.
- **Call-site stubs:** leave viral/dynamic/theme stubs as-is for now (dead for prompt when `post_text` exists) to minimize blast radius; optional cleanup of unused args is tech-debt / follow-up, not this plan.
- **Config block unused:** out of scope; document as follow-up if product wants per-type styles later (with the *new* muted style, not current neon copy).

## Implementation Notes for worker

- Prefer smallest diff; match existing logging style and Russian log messages where touching nearby lines.
- Truncation: if needed for LLM input, truncate `post_text` consistently (e.g. 500–800 chars) — document in code comment only if used.
- Example Desired Style direction (wording up to implementer, must meet acceptance):

  > Clean editorial photography OR minimal flat vector illustration; muted natural colors; sharp clear subject; simple composition. No text, letters, logos, watermarks, or UI. No neon, psychedelic gradients, oil-paint swirls, or abstract vortex.

- Fallback example direction:  
  `Muted editorial photograph of a single clear subject, natural light, simple background, no text, no neon`

## Risks

| Risk | Mitigation |
|------|------------|
| Empty/short `post_text` → weak visuals | Fallback to `image_prompt_text` stub |
| LLM still emits neon prompts | Strong negatives + new example + new fallback |
| Image model quality=low still soft | Out of scope; style fix first |
| Deploy drift SoT vs `/opt` | IMG-004 checklist mandatory |

## Next Steps

Execute with: `/orchestrate execute orch-2026-10-27-19-29-image-prompt`  
Or: `/orchestrate execute` (latest active)
