# Capability matrix — what works on which OpenHarmony build

This matrix aggregates hardware-in-the-loop probe results across devices and
system builds. Every row comes from `harmony-use probe` on real hardware —
never from documentation. To contribute a read-only report, run
`harmony-use probe --level L0 --report` and use the *probe-report* issue
template. For input verification install [the helper](../helpers/helper_app/README.md)
and use L1. Both L1 and L2 inject input and may overwrite the clipboard.

Legend: ✅ works · ❌ verified broken/absent · ⚠️ partial/ambiguous · ➖ not probed

## PC-class devices

| capability | HAD-W32 (2in1) OH-7.0.0.x (pre-130) | HAD-W32 (2in1) OH-7.0.0.130 api26 |
|---|---|---|
| shell-exec (hdc shell) | ✅ | ✅ |
| device-params | ✅ | ✅ |
| display-info (DMS, density) | ✅ | ✅ (3120×2080 @1.9) |
| snapshot-display | ✅ | ✅ |
| dump-layout | ✅ | ✅ |
| window-list (WMS) | ✅ | ✅ |
| pasteboard-read (metadata) | ✅ | ✅ |
| multimodal-input (cursor/timestamps) | ✅ | ✅ |
| key-release-cross-process | ❌ per-process key state (2026-10-16) | ❌ still per-process (2026-12-10 probe) |
| click-single-c-delivery (`-M -c`) | ❌ no-op even at WM level (2026-10-29, control-tested) | ✅ **delivers end-to-end** (helper counter, 2× reproduced 2026-12-11) — capability unlocked in this build |
| click-paired-delivery | ✅ | ✅ (Settings navigation 2026-12-10; helper counter 2026-12-11) |
| inputtext-ascii | ➖ | ❌ **mangled by Chinese IME composition**: `huabc123` → `换成23` (digit `1` selects candidate #1; 2× reproduced 2026-12-11) |
| inputtext-utf8 | ➖ | ✅ round-trip verified (2026-12-11) |
| swipe-scroll | ✅ | ✅ list scrolled item 00→07 in helper (2026-12-11) |
| keyevent-delivery | ✅ | ⚠️ unknown — key pad saw nothing, focus routing unresolved (2026-12-11) |
| hover-event (PC) | ✅ | ✅ hover observed in helper (2026-12-11) |
| right-click-event | ✅ | ✅ btn=right(2) act=press observed in helper (2026-12-11) |

## Phones / tablets

### SGT-AL10 phone · OpenHarmony 7.0.0.130 · API 26

On 2026-12-13, two fresh Helper 0.2.1 sessions over wireless HDC (one
`cli`, one `server`) produced identical verdicts for all 17 probes.

| Level | Capability | Observed result |
|---|---|---|
| L0 | shell-exec, device-params | ✅ Echo round trip and build identity |
| L0 | display-info, snapshot-display | ✅ 1320×2848, density 3.375, 320×690 JPEG |
| L0 | dump-layout, window-list | ✅ 50 compact elements (probe limit), 6 visible windows |
| L0 | pasteboard-read, multimodal-input | ✅ Clipboard metadata and cursor data readable. The pointer was hidden at (-1, -1). |
| L1 | tap-delivery | ✅ Helper counter 0 → 1 |
| L1 | swipe-scroll | ✅ First visible list row 00 → 04 |
| L1 | keyevent-delivery | ✅ Key pad reported `PROBE_KEY:code=2017` for `a` before the text tests |
| L1 | inputtext-ascii | ✅ `huabc123` matched in the helper mirror |
| L1 | inputtext-utf8 | ✅ `探针中文` matched in the helper mirror |
| L1 | click-paired-delivery, click-single-c-delivery, hover-event, right-click-event | ➖ PC mouse probes skipped on this phone |

The text results apply to the tested ArkUI field and input method. During
the server run, the clipboard timestamp changed and the owner was `testserver`.
Keep important clipboard contents elsewhere before L1 or L2. Tablet results
are still pending.

## v0.4.0 semantic acceptance (Helper 0.2.1 subset)

On 2026-12-15, reproducible semantic acceptance ran on **HAD-W32 (PC)** and
**SGT-AL10 (phone)** on OpenHarmony 7.0.0.130 (API 26) with Helper 0.2.1 across
both **HDC `cli`** and **HDC `server`** transports (80 scored runs: 5 rounds × 4
tasks per device/transport cell; `observe` + `wait_for`, `click` + `expect`,
`fill` `"方案A12"` via `paste`, and `scroll_into_view` `PROBE_ITEM_22` via
`wheel=60` on PC / `swipe=0.6` on phone after dismissing the soft keyboard):

| Device | Transport | Observe+Wait | Click+Expect | Fill (`方案A12`) | Scroll (`PROBE_ITEM_22`) | Total |
|---|---|---:|---:|---:|---:|---:|
| HAD-W32 (PC) | `cli` | 5/5 (med 2.96s) | 5/5 (med 6.91s) | 5/5 (med 11.00s) | 5/5 (med 13.96s) | **20/20** |
| HAD-W32 (PC) | `server` | 5/5 (med 2.33s) | 5/5 (med 6.00s) | 5/5 (med 8.85s) | 5/5 (med 11.87s) | **20/20** |
| SGT-AL10 (Phone) | `cli` | 5/5 (med 3.84s) | 5/5 (med 8.67s) | 5/5 (med 14.60s) | 5/5 (med 18.08s) | **20/20** |
| SGT-AL10 (Phone) | `server` | 5/5 (med 3.44s) | 5/5 (med 7.64s) | 5/5 (med 12.49s) | 5/5 (med 16.85s) | **20/20** |

- **Overall**: **80/80** passed across all four cells; **0** false successes, **0** misclicks, **0** unintended retries, and **0** unflagged pending restores.
- **CLI & MCP parity (`cli` on both devices)**: All four semantic tasks, `--dry-run` zero-write checks, CLI domain failures (`exit 1` with redacted `stdout` JSON and empty `stderr`), CLI usage errors (`exit 2`), MCP `32`/`40` tools, `isError=true` redaction, post-failure `ping`, and separate-process multi-device `--target` binding passed.
- **Standalone real-device checks**:
  - Stale `ref` rejection and Settings-overlay occlusion blocking (`occluded` on PC, `scope_not_ready` on phone) passed with zero dispatches.
  - PC Chinese IME mangling of ASCII `huabc123` under `uitest` was caught (`echo_mismatch`, zero false success), while `paste` delivered `huabc123`, `中文替换99`, empty clear, and `paste_restore` (with a fresh local `text/plain` baseline, confirmed restored locally) cleanly.
  - Phone `uitest` ASCII/Chinese, `paste` replace/clear, and idempotent `already_matched` zero-input passed.
  - PC explicit `swipe=0.6` and bounded `max_steps_exhausted` exit on a missing list item (`PROBE_ITEM_999`) passed on both devices.

> **Coverage boundary**: This acceptance measures the **Helper 0.2.1 semantic subset** only. System Settings navigation, cross-window switching, and tablet hardware remain outside this score.

## Notes on reading this matrix

- A capability flipping ❌→✅ between builds is a **capability unlock**; the
  reverse is a regression. `harmony-use probe --diff` automates this comparison
  on your own device.
- `click-single-c-delivery` is the canonical example of build-dependent
  behavior: broken on an earlier 7.0.0 build, partially changed on 7.0.0.130.
  harmony-use never relies on it regardless — the paired-sequence click is
  verified on both.
- Probes that depend on the helper app show ➖ until someone with the helper
  installed contributes a row.
