# harmony-use helper app (probe surface + clipboard writer)

This is the **optional** companion app for harmony-use. One bundle,
`org.harmonyuse.helper`, provides three abilities:

| Ability | Purpose |
|---|---|
| `EntryAbility` | Deterministic probe surface used by `harmony-use probe --level L1` to verify input injection channels end-to-end |
| `ClipboardAbility` | Writes the system pasteboard with a request-specific write receipt, enabling `type_text(mode="paste")` for terminals, Electron windows, and other hosts where `uitest inputText` is unreliable |
| `PreserveAbility` | Foreground `paste_restore` window for HarmonyOS PCs. Holds one local plain-text record in memory for up to two minutes. |

Without the helper, L1 probes report `skip`. Unconfigured `auto` uses `uitest`.
Explicit `paste` reports an error if it cannot discover the writer.

## Why a helper at all?

HarmonyOS gives sandboxed shells no way to (a) know exactly which injected
events an application actually received, or (b) write the system clipboard.
The probe surface solves (a) by exposing simple visible state — counter,
mirrored input text, last mouse/key/hover report — as plain accessibility-tree
text with stable `PROBE_*` prefixes. Because the harness observes the same
tree any agent would, a passing probe means the *entire* injection → delivery →
perception loop works on the current device build, not just the sender side.

## Build & install

1. Copy this directory outside the repository and open it with DevEco Studio (or use the
   `devecocli`/`hvigorw` command line).
2. Signing is deliberately unconfigured (`build-profile.json5` ships an empty
   `signingConfigs`). Either use DevEco Studio **automated signing** logged
   into your Huawei account, or drop your own debug certificate material into
   `build-profile.json5` (`certpath`/`profile`/`storeFile`/passwords).
3. If you change `bundleName`, keep it consistent everywhere and pass the new
   spec to harmony-use (see below).
4. Build the debug HAP and install it:

```sh
hvigorw assembleHap --mode module -p product=default -p buildMode=debug --no-daemon
hdc -t <device> install -r entry/build/default/outputs/default/entry-default-signed.hap
```

## Use

Once installed with the default bundle name, probes find it automatically:

```sh
harmony-use probe --level L1            # helper-backed injection verification
harmony-use probe --level L2 --save     # archive a full report
harmony-use probe --level L2 --diff ~/.cache/harmony-use/probes/probe_xxx.json
```

Override the target when using a custom bundle name:

```sh
harmony-use probe --level L1 --helper your.bundle/EntryAbility
# or
export HARMONY_USE_HELPER=your.bundle/EntryAbility
```

Explicit `--mode paste` discovers the default writer for one call. **Pasting
overwrites the clipboard without restoring it.** To use paste for every
nonempty `auto` input, set the writer explicitly.

```sh
export HARMONY_CLIPBOARD_HELPER=org.harmonyuse.helper/ClipboardAbility
```

Set `HARMONY_CLIPBOARD_HELPER=off` to disable writer discovery and environment-based
paste. System `uitest inputText` can still overwrite the clipboard on some builds.
Probe discovery is independent.

## Ordinary paste (helper 0.2.1+)

The client sends `action=set_confirmed`, a random 32-digit lowercase hex
`request` and the UTF-8 payload in `text_b64`. After `setData` resolves, the
helper emits `written <request>` under the `HUClipboard` hilog tag. The receipt
contains no clipboard data. Older clients may still send `action=set` without
a receipt. A missing or mismatched receipt, a failed write or inconsistent
clipboard metadata stops paste and Enter. A write can outlive the client
timeout. Check the target and clipboard before retrying.

## Foreground clipboard preservation (helper 0.2.0+)

Run `harmony-use type "huabc123" --mode paste_restore --json` with the target
window focused on display 0. The SDK opens a separate window, clicks the
system PasteButton, checks the per-request status and minimizes the window.
The helper requires API 18+ and the PC window manager's minimize control.
It uses no restricted read permission. The original PasteData stays in
helper memory. The UI reports a request ID and state only.

After Ctrl+V (Ctrl+Shift+V in HiShell), a verified text edit triggers the
Restore clipboard button. Unverified edits return `ok=false` and `detail.requires_user_action=true`.
Stop automation, check the target and select
**Restore clipboard** or **Discard snapshot** yourself. A changed clipboard
blocks restoration. Closing the window, process death or timeout loses the
snapshot. A restore creates a new clipboard entry owned by the helper.
The check and write are separate system calls, so avoid concurrent copies.
Input modes share `--mode auto|uitest|paste|paste_restore` across SDK, CLI, and MCP (`HARMONY_CLIPBOARD_HELPER=bundle/ability` opts `auto` into paste; `off` disables discovery).

## Probe surface contract

`entry/src/main/ets/pages/Index.ets` renders, top to bottom:

| Tree text | Trigger |
|---|---|
| `PROBE_CLICK_COUNT:<n>` | increments on button click (the text *is* the button label, so tree bounds are the click target) |
| `PROBE_MOUSE:btn=<name>(<num>) act=press` | mouse press on the mouse pad |
| `PROBE_HOVER:<yes\|no>` | hover state of the hover pad |
| `PROBE_KEY:code=<num>` | key-down received by the focusable key pad |
| `PROBE_INPUT` | TextInput placeholder (injection target marker) |
| `PROBE_TEXT:<content>` | live mirror of the TextInput content |
| `PROBE_ITEM_<00..99>` | scrollable list rows |

Keep this contract stable: `harmony-use` probes parse these exact prefixes.
If you extend the surface, add rows here and new probe ids rather than
changing existing prefixes.
