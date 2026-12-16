# OpenHarmony device quirks — hardware-verified injection & perception truths

Everything in this document was established by **hardware-in-the-loop experiments on real
OpenHarmony devices** (primarily a MateBook Pro-class 2in1 PC, HAD-W32, API 26,
OpenHarmony 7.0.0.x, 3120×2080 @ ~1.9x scale). These behaviors are **not** documented in
the official `uinput`/`uitest` help text, and several of them are build-dependent — code
that ignores them fails silently in exactly the way computer-use automation cannot afford.

harmony-use's input layer is written to comply with every rule below. If you add a new
injection path, read this file first.

## Mouse clicks

### 1. Never use single-command `uinput -M -c <btn>` clicks

- **2026-10 (earlier 7.0.0 build)**: `uinput -M -m x y -c 0` is a **no-op** — window focus
  does not change and the target application observes at most a hover-clearing event.
  Verified with a control experiment against a normal (non-floating) application window,
  so it is not window-type specific.
- **2026-12-10 (7.0.0.130)**: the same command was observed moving WM focus, i.e. behavior
  **changed between builds**. App-side delivery remains unverified.

Because behavior is build-dependent, `-M -c` must never be relied on. The verified
implementation builds clicks as a move + paired down/up sequence inside **one** invocation:

```
uinput -M -m <x> <y> -i 150 -d <btn> -i 120 -u <btn>
```

Verified end-to-end on 2026-12-10: a single click delivered through this sequence navigated
the system Settings app (sidebar row → subpage), confirmed via accessibility-tree diff.
Double/triple clicks repeat the `-d/-u` cycle in the same invocation with a short gap.

### 2. `-M -m` alone only hovers — it never focuses

Moving the injected mouse produces hover events only. A window that requires OS focus
(e.g. before typing) must receive a real click. Hover-canceling side effects also exist:
injected *touch* clicks cancel the hover state of mouse-driven UI.

### 3. Injected mouse press-drag does not trigger PanGesture

`uinput -M -d 0` + `-m` + `-u 0` (press, move, release) is **not** recognized as a pan
gesture by ArkUI components, although a physical mouse doing the same motion is. Use
`uinput -M -g x1 y1 x2 y2 <ms>` (smooth drag) or the touch `swipe`/`drag` paths instead.

### 4. `mouse_down`/`mouse_up` across separate calls are a hazard

Each harmony-use action spawns a fresh `uinput` process. Keyboard key state is verifiably
tracked per process (see below), and mouse button state is suspected to behave the same
way. A `mouse_up` issued in a different process than its `mouse_down` may be rejected,
leaving the button logically stuck. Prefer `click()`/`drag()`, which pair down/up inside a
single invocation. The `mouse_down`/`mouse_up` API is retained for custom interactions but
carries this risk until disproven.

## Keyboard

### 5. Key state is tracked per process — always pair `-d`/`-u` in one invocation

Verified 2026-10-16:

- `uinput -K -d <key>` in process A followed by `uinput -K -u <key>` in process B fails with
  `please press the <key> key first` — **the release is never injected**.
- A process that exits while a key is held leaves the key **permanently stuck system-wide**
  (`you have a key X not release`), polluting all subsequent input — including physical
  keyboard input — until the same key is re-pressed and released inside a single invocation.
- `-d` prints nothing; only `-u` echoes (`you raised the key X`) — never use echo output to
  judge whether a press happened.

Correct pattern — any combo in one invocation, release in reverse order:

```
uinput -K -d 2045 -d 2049 -u 2049 -u 2045   # Alt+Tab
```

### 6. One invocation = one option group (`-K` or `-M`)

`uinput` accepts a single device option group per invocation. Consequently **Shift+wheel
horizontal scrolling cannot be expressed at all**: the Shift press cannot span the wheel
injection. harmony-use implements horizontal scrolling as a horizontal
`uitest uiInput swipe` instead (verified stable on PC).

## Touch injection

### 7. Scrolling content: use `uitest uiInput swipe`, never `drag` or `uinput -T -m`

- `uinput -T -m` (touch movement) aimed at a window can make the window **disappear
  entirely** when the path strays outside the window rect. The same coordinates are
  stable with `uitest uiInput swipe`.
- `uitest uiInput drag` along a large distance ending near a window edge can be captured
  by the window manager as a window-move gesture and **minimize the window**. Reserve
  `drag` for targets that are genuinely draggable (selections, rails); scroll content with
  `swipe` only.
- Injected touch clicks **cancel hover** and do **not** move the physical cursor position.

## Perception truths

### 8. Coordinates are physical pixels — and windows drift

Injection APIs take physical pixels. The accessibility tree bounds are also physical
pixels (verified: full-width containers report the physical panel width, 3120 on the
reference device). Logical/screenshot coordinates must be mapped — harmony-use does this
via `CoordinateMapper` and the display scale.

Window geometry is **not stable** across interactions: resizing, bottom-anchored windows,
and focus changes all move windows. Verified failure mode: a click issued at stale
coordinates lands on the window (or app) underneath, producing *no observable response in
the target app* — the hallmark symptom. **Re-dump layout immediately before every
interaction** and treat "click had no effect" as a coordinate problem first, not an app bug.

### 9. `uitest dumpLayout` blind spots

- Content outside the viewport is absent from the tree (lazy containers are not materialized).
- Nodes with `opacity=0` are still present in the tree — "element disappeared" judgments
  must use screenshot pixels, not tree presence.
- When a popup/overlay is open, the dump may capture the underlying window — trust the
  screenshot over the tree for what is actually visible.
- Floating windows (`TYPE_FLOAT`) do not necessarily appear in `window list`-style APIs;
  the accessibility dump is the authority for their content.

## HDC host client ↔ server transport (`hdc 3.2.0c` / `3.2.0f`)

These observations apply strictly to the **host-side `hdc` client ↔ local `hdc` server**
TCP protocol (independent of device-side `hdcd` wire versions). Verified via packet
capture and hardware runs on:

- **HarmonyOS PC HAD-W24** (host `hdc 3.2.0c`, local loopback target `127.0.0.1:39609`)
- **macOS host → wireless HAD-W32** (host `hdc 3.2.0f`)

### 10. Listening port offset (`+10000`) & mandatory `OHOS HDC` banner verification

- On **HAD-W24 (`hdc 3.2.0c`)**, the binary hardcodes `::ffff:127.0.0.1:8710`, yet the
  daemon actually listens on `18710` (`hdc -m -s ::ffff:127.0.0.1:18710`). Connecting to
  `127.0.0.1:8710` returns `Connection refused`, even though `hdc list targets` works
  with `OHOS_HDC_SERVER_PORT` unset, `8710`, or `18710` without restarting the server
  (internal `+10000` port mapping).
- On **macOS (`hdc 3.2.0f`)**, the daemon listens directly on `::ffff:127.0.0.1:8710`
  (no `+10000` offset).
- **Rule**: Never assume `OHOS_HDC_SERVER_PORT` or `8710` is the literal listening port.
  `HdcServerTransport` uses two-step discovery: collect deduplicated candidate ports
  (explicit `--server-port` / `HARMONY_HDC_SERVER_PORT` / `OHOS_HDC_SERVER_PORT` /
  running `hdc -m -s` process args / `8710`, plus `port + 10000` where `< 65536`), then
  TCP-connect to each candidate and accept **only** a peer that sends a valid `OHOS HDC`
  banner frame. Process cmdline scanning is verified on Linux, macOS, and HarmonyOS PC
  and treated as best-effort elsewhere.

### 11. Safe 48-byte handshake — echo the exact 12-byte server banner

Every TCP connection opens one channel for one command. Upon connect, the server
immediately sends a 48-byte handshake frame (`4B` big-endian length `44` + `44B` payload):

```text
Server -> Client: 12B banner (b"OHOS HDC   H") + 4B channelId + 28B zero padding
Client -> Server: exact 12B server banner + 32B UTF-8 connectKey (zero-padded)
```

- Global commands (`list targets`, `fport ls`, `tconn`) send 32 zero bytes for
  `connectKey`; target-scoped commands (`shell`, `file send`/`recv`) send the target
  connect key (e.g. `127.0.0.1:39609`).
- **Version compatibility**: The handshake carries no plaintext client version string.
  Echoing the exact 12-byte banner sent by the server prevents triggering an `hdc`
  server restart (verified via unchanged server PID across repeated runs and differential
  tests on `hdc 3.2.0f`).

### 12. Wire framing, CRLF normalization & client-participating file transfers

- **Text commands**: Sent as `4B` big-endian length + UTF-8 command + trailing ` `.
  The `hdc 3.2.0f` client frames `shell` literally as `shell "<cmd>" ` (without
  escaping inner double quotes and preserving embedded newlines, matching `shell_batch`).
- **Line endings**: Raw socket frames contain `
` (e.g. `b"[Empty]
"`), whereas
  `HdcCliTransport` uses `subprocess.run(text=True)` which translates `
`/`
` to
  `
`. `HdcServerTransport` decodes with `utf-8(errors="replace")` and normalizes
  `
`/`
` -> `
` so parsers and exit-code sentinels behave identically.
- **File transfer (`file recv` / `file send`)**: Not a server-only disk write — the
  client participates in a framed binary protocol using little-endian `uint16` opcodes:
  `CMD_FILE_INIT` (`0x0bb8`), `CMD_FILE_CHECK` (`0x0bb9`, protobuf `TransferConfig`),
  `CMD_FILE_BEGIN` (`0x0bba`), `CMD_FILE_DATA` (`0x0bbb`, 64-byte protobuf
  `TransferPayload` header + uncompressed payload chunks), `CMD_FILE_FINISH` (`0x0bbc`),
  `CMD_KERNEL_CHANNEL_CLOSE` (`0x0002`), and `CMD_KERNEL_WAKEUP_SLAVETASK` (`0x000c`).

### 13. Transport fallback & disconnect retry boundaries

- `HdcServerTransport` **never** starts or restarts the local `hdc` server. If no server
  is listening, `transport="auto"` falls back to `HdcCliTransport` (which manages server
  startup) and records `fallback_reason` in `selftest` and `probe`.
- **Fallback is strictly pre-dispatch** (connection/handshake only). Once a command has
  been written to the socket, mid-flight errors raise immediately and never fall back or
  re-run via CLI, preventing duplicate clicks, key injections, or installs.
- Disconnect reconnect (`_reconnect_once`) is opt-in (`retry_on_disconnect=True`) for
  idempotent read-only queries (`shell_readonly`, `shell_batch_readonly`, `recv_file`),
  and disabled by default for side-effecting commands and `send_file`.

## Verification history

| Date | Build | Truth established |
|---|---|---|
| 2026-10-16 | 7.0.0 (earlier) | per-process key state; stuck-modifier pollution; pairing rules |
| 2026-10-29 | 7.0.0 (earlier) | `-M -c` click no-op (control-tested); paired sequence works; `-m` = hover only |
| 2026-11-11 | 7.0.0.x | `uinput -T -m` window dismissal; `uitest uiInput swipe` stability |
| 2026-11-17 | 7.0.0.x | edge `drag` captured as window-move; swipe-for-scroll rule |
| 2026-12-10 | 7.0.0.130 | `-M -c` behavior changed (moves WM focus) — build-dependent, still banned; paired click verified end-to-end app-side via Settings navigation; horizontal scroll implemented as swipe |
| 2026-12-11 | host `hdc 3.2.0c` / `3.2.0f` | client↔server 48B `OHOS HDC` handshake (echo 12B banner, PID unchanged); HAD-W24 `+10000` port offset (`8710`→`18710`) vs macOS `8710`; raw `\r\n` normalization; framed `file send`/`recv` opcodes (`0x0bb8`–`0x0bbc`) |

## Addendum 2026-12-11 — first helper-instrumented L1 probe results (HAD-W32, OpenHarmony-7.0.0.130)

- **`uinput -M -c` now delivers end-to-end on this build** (click counter incremented inside the probe helper, reproduced 2/2). On the earlier October build it was a verified no-op even at the window-manager level. Treat single-command `-c` as build-dependent: never rely on it, because machines on older builds silently drop it. harmony-use keeps the paired down/up sequence, which is verified working on *both* generations.
- **`uitest inputText` ASCII letters are captured by the active Chinese IME composition.** Injecting `huabc123` reproducibly produced `换成23` in the target field: the letters were eaten as pinyin composition and the digit `1` committed candidate #1 (`换成`); only trailing digits landed. UTF-8 Chinese text round-trips fine. Consequence: never type ASCII credentials/URLs/commands into ArkUI fields via inputText on a Chinese-IME system — use clipboard paste mode instead.
- **keyevent delivery verified (`PROBE_KEY:code=2017`)**: on fresh launch with `defaultFocus(true)`, `uinput -K` key `a` immediately reached the helper app (`code=2017`). The earlier `unknown` verdict occurred because ArkUI `Text` with `.focusable(true)` does not take focus on click without `.focusOnTouch(true)` after `TextInput` steals focus (fixed in `helpers/helper_app/.../Index.ets`).

## Addendum 2026-12-12 — clipboard preservation ([Helper guide](../helpers/helper_app/README.md#foreground-clipboard-preservation-helper-020))

Tested on one HAD-W32 PC running OpenHarmony 7.0.0.130 (API 26). The stock
`org.harmonyuse.helper` 0.1.0 advertises an enabled, visible `ClipboardAbility`
under `hapModuleInfos[].abilityInfos[]` in `bm dump -n`. Explicit paste delivered
`huabc123中文` exactly. The L1 ASCII probe still produced `换成23` for `huabc123`.

The following experiments used temporary debug builds and synthetic text copied
in HiShell. The stock helper only writes the clipboard.

| Experiment | Observed result |
|---|---|
| Direct `getData()` in `ClipboardAbility` without `READ_PASTEBOARD` | Returned zero records even though HiShell owned one local `text/plain` record and Ctrl+V delivered it intact. A helper-written sample also yielded zero records. |
| Declare `ohos.permission.READ_PASTEBOARD` | Build and signing succeeded. Installation failed with code `9568289` for this permission under the existing debug profile. |
| Foreground `PasteButton` without the declared permission | The success callback read one matching record. The helper kept the `PasteData` in memory, wrote temporary text and later wrote the saved data back. Ctrl+V into the probe field verified both values. The owner changed from HiShell to the helper. |
| Paste into another application | Copied `hu13Old789` in HiShell. After the helper saved the record and wrote `hu13New456`, Ctrl+Shift+V displayed the temporary text at the terminal prompt. The command was never submitted. After restoration, Ctrl+V in the probe field reproduced `hu13Old789`. |
| Another copy before restoration | `getChangeCount()` went from 47 to 49. The helper skipped restoration. Ctrl+V verified the newer HiShell text. |

An empty read cannot establish that the clipboard was empty. Treat the foreground
flow as interactive. It requires focus changes and a live helper process. A
change-count check and a subsequent write are separate operations. Clearing or
expiration can leave the count unchanged. Check for data as well, and skip
restoration on ambiguous state. These tests cover one local plain-text record.
Rich text, images, URIs, multiple records and remote data remain unverified.

See Huawei's [pasteboard permission guide](https://developer.huawei.com/consumer/cn/doc/HarmonyOS-Guides/get-pastedata-permission-guidelines/)
and [SystemPasteboard API](https://developer.huawei.com/consumer/cn/doc/harmonyos-references/js-apis-pasteboard/).

### System input can also write the clipboard

With `HARMONY_CLIPBOARD_HELPER=off` and a fresh helper input field, the default
CLI mode dispatched only `uitest uiInput inputText` for `中文复测`. Pasteboard
metadata showed a new timestamp and owner `testserver`. Ctrl+V in another
freshly launched, empty field reproduced the exact text. The same change of
owner occurred in an MCP session after explicit paste followed by unconfigured
`auto`. The trace showed one helper launch, followed by `uitest` for the second
call. On this build, disabling the helper does not guarantee preservation of
clipboard contents. This also matters for the L1 UTF-8 probe.

### Phase 1 behavior and follow-up for #13

- Discover the default bundle and its enabled, visible `ClipboardAbility` only
  on an explicit `mode="paste"` request. Keep discovery local to that request.
  Caching the result in `device.clipboard` would change subsequent `auto` calls.
- Preserve today's `auto` behavior. With an explicitly configured backend,
  every nonempty string uses paste. Otherwise use `uitest`. Document the
  clipboard overwrite and the Chinese IME limitation. ASCII alone cannot
  identify the active IME or establish consent to overwrite the clipboard.
- Set `HARMONY_CLIPBOARD_HELPER=off` to disable helper discovery and
  environment-based paste. An explicit SDK backend takes precedence.
  If disabled or unavailable, fail explicit paste before sending Ctrl+V.
- Evaluate interactive preservation separately. Require positive evidence of
  a successful snapshot before writing and of paste completion before restoring.
  The existing `aa start` result and fixed delay prove neither. Keep snapshots
  on the device and out of logs, UI trees and reports.

### Phase 2 verification on the same PC (helper 0.2.0)

- The foreground `PreserveAbility` window exposed the system PasteButton, a
  per-request status marker and `EnhanceMinimizeBtn`. On this build
  `moveAbilityToBackground()` left the window focused. Clicking the window
  manager's minimize button returned focus to the original text field.
  Starting the singleton again with the same request ID brought the snapshot
  back into view without sending the payload twice.
- SDK, MCP over the CLI transport and CLI over the server transport delivered
  mixed ASCII and Chinese text to the helper field. After the helper
  acknowledged restoration, a separate Ctrl+V reproduced the original
  synthetic text. The CLI submit case rechecked focus and edited text
  before sending Enter.
- HiShell accepted Ctrl+Shift+V. Its terminal surface exposed no verifiable
  text edit, so the result was `manual`. The test text remained unsubmitted
  at the prompt and the restore button completed the operation.
- A write between staging and restoration produced `changed`. A separate
  Ctrl+V confirmed the newer sample survived. The change-count check and
  write remain separate operations. This test covers a detectable intervening
  write and cannot rule out a race between the check and write.
### Sandboxed / no-CLI-`hdc` `--transport server` bootstrap

- When running inside a sandbox where the `hdc` CLI binary is unavailable or blocked from spawning, start a local TCP `hdc` daemon on the host (`hdc -m -s ::ffff:127.0.0.1:8710`, or `18710` on HarmonyOS PC) and use `--transport server` (`--server-port` specifies that local HDC server TCP port, not the device `--target` port).
- `HdcServerTransport` resolves targets lazily so zero-target servers can still run `list_targets()` and `harmony-use --allow-device-admin --transport server connect <ip:port>`.
