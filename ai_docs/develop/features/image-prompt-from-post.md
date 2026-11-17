# Image Prompt from Post Text

**Status:** ✅ Implemented  
**Date:** 2026-10-27  
**Orchestration:** `orch-2026-10-27-19-29-image-prompt`  
**Report:** [2026-10-27-image-prompt-from-post-implementation.md](../reports/2026-10-27-image-prompt-from-post-implementation.md)  
**Plan:** [2026-10-27-image-prompt-from-post.md](../plans/2026-10-27-image-prompt-from-post.md)

## Description

AI image generation for scheduled/strategy posts uses a visual prompt derived from the finished post body (`post_text`), not from topic stubs. Style guidance prefers muted editorial photography or minimal flat vector illustration and forbids text-in-image and neon/oil/vortex aesthetics.

## How It Works

1. `ImagePostHelper.create` loads structured content and takes `post_text`.
2. Prompt source = stripped `post_text`, or caller `image_prompt_text` if post text is empty.
3. `ImagePromptPort.create_prompt` → bot `create_image_prompt_from_text` builds a short English visual prompt (editorial/flat, muted, no text/neon).
4. On successful image path, alt text is `Illustration for post: {snippet}` from post text (stub only if post empty).

## Usage

Call sites (viral / dynamic / ThemePostHelper) keep passing `image_prompt_text` for API compatibility; the helper ignores it for prompt input when `post_text` is present.

## Components

- `ImagePostHelper` — `app/strategies/image_post.py`
- Image prompt ports — `app/strategies/ports.py`
- Meta-prompt + fallback — `app/bluesky_bot_v2.py` → `create_image_prompt_from_text`
- Tests — `tests/test_image_post_helper_strat004.py`

## Known Issues

- `bot_config.json` `image_generation_prompts` still unused / old neon copy — follow-up for config-driven styles.
- Topic stubs at call sites remain as unused args when post text exists.

## Related Tasks

- IMG-001 … IMG-004 (orchestration `orch-2026-10-27-19-29-image-prompt`)
