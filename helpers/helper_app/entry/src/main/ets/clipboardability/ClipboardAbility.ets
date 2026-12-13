// MIT License — harmony-use clipboard helper.
import { UIAbility, Want } from '@kit.AbilityKit';
import { pasteboard } from '@kit.BasicServicesKit';
import { util } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';

export default class ClipboardAbility extends UIAbility {
  private async handleWant(want: Want): Promise<void> {
    const action = String(want.parameters?.action ?? '');
    const request = String(want.parameters?.request ?? '');
    const confirm = action === 'set_confirmed' && /^[a-f0-9]{32}$/.test(request);
    try {
      // Keep 'set' for older clients. Never log the clipboard or exception data.
      if (confirm || action === 'set') {
        const encoded = String(want.parameters?.text_b64 ?? '');
        const bytes = new util.Base64Helper().decodeSync(encoded);
        const text = util.TextDecoder.create('utf-8').decodeToString(bytes);
        const data = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, text);
        await pasteboard.getSystemPasteboard().setData(data);
        if (confirm) {
          hilog.info(0x0000, 'HUClipboard', 'written %{public}s', request);
        }
      }
    } catch {
      if (confirm) {
        hilog.error(0x0000, 'HUClipboard', 'failed %{public}s', request);
      }
    } finally {
      setTimeout(() => {
        this.context.terminateSelf().catch(() => {
          console.error('harmony-use clipboard helper failed to close');
        });
      }, 50);
    }
  }

  async onCreate(want: Want): Promise<void> {
    await this.handleWant(want);
  }

  async onNewWant(want: Want): Promise<void> {
    await this.handleWant(want);
  }
}
