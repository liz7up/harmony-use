// MIT License — one in-memory snapshot per foreground helper instance.
import { Want } from '@kit.AbilityKit';
import { pasteboard } from '@kit.BasicServicesKit';
import { util } from '@kit.ArkTS';

class PreserveSession {
  private request: string = '';
  private encoded: string = '';
  private saved: pasteboard.PasteData | undefined = undefined;
  private written: number = 0;
  private timer: number = -1;
  private expires: number = 0;
  private state: string = 'closed';

  private active(id: string, state: string): boolean {
    return this.request === id && this.state === state;
  }

  private publish(state: string): void {
    this.state = state;
    AppStorage.setOrCreate('clipStatus', this.request + ':' + state);
  }

  clear(state: string): void {
    clearTimeout(this.timer);
    this.encoded = '';
    this.saved = undefined;
    this.written = 0;
    this.publish(state);
  }

  open(want: Want): void {
    const request = String(want.parameters?.request ?? '');
    // Reopening a minimized window must never replace an active snapshot.
    if (this.saved || this.state === 'reading' || this.state === 'writing' ||
        this.state === 'restoring' || this.state === 'ready') {
      return;
    }
    if (!/^[a-f0-9]{32}$/.test(request)) {
      return;
    }
    this.request = request;
    this.encoded = String(want.parameters?.text_b64 ?? '');
    if (!this.encoded) {
      this.clear('lost');
      return;
    }
    this.expires = Date.now() + 120000;
    this.publish('ready');
    this.timer = setTimeout(() => { this.clear('expired'); }, 120000);
  }

  async stage(): Promise<void> {
    if (this.state !== 'ready') {
      return;
    }
    if (Date.now() >= this.expires) {
      this.clear('expired');
      return;
    }
    const id = this.request;
    this.publish('reading');
    try {
      const board = pasteboard.getSystemPasteboard();
      const before = board.getChangeCount();
      if (before <= 0 || !board.hasDataSync() || board.isRemoteData()) {
        this.clear('unsupported');
        return;
      }
      const original = await board.getData();
      if (!this.active(id, 'reading')) {
        return;
      }
      const types = original.getMimeTypes();
      if (original.getRecordCount() !== 1 || types.length !== 1 ||
          types[0] !== pasteboard.MIMETYPE_TEXT_PLAIN || !original.getPrimaryText()) {
        this.clear('unsupported');
        return;
      }
      const bytes = new util.Base64Helper().decodeSync(this.encoded);
      const text = util.TextDecoder.create('utf-8').decodeToString(bytes);
      const temporary = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, text);
      const property = temporary.getProperty();
      property.shareOption = pasteboard.ShareOption.LOCALDEVICE;
      temporary.setProperty(property);
      if (!text || Date.now() >= this.expires || !board.hasDataSync() || board.isRemoteData() || board.getChangeCount() !== before) {
        this.clear('changed');
        return;
      }
      this.saved = original;
      this.encoded = '';
      this.publish('writing');
      await board.setData(temporary);
      if (!this.active(id, 'writing')) {
        return;
      }
      this.written = board.getChangeCount();
      if (this.written !== before + 1) {
        this.clear('changed');
        return;
      }
      this.publish('staged');
    } catch {
      if (this.request === id) {
        this.clear('failed');
      }
    }
  }

  async restore(): Promise<void> {
    if (this.state !== 'staged' || !this.saved) {
      return;
    }
    if (Date.now() >= this.expires) {
      this.clear('expired');
      return;
    }
    const id = this.request;
    const board = pasteboard.getSystemPasteboard();
    this.publish('restoring');
    try {
      if (!board.hasDataSync() || board.isRemoteData() || board.getChangeCount() !== this.written) {
        this.clear('changed');
        return;
      }
      await board.setData(this.saved);
      if (this.active(id, 'restoring')) {
        this.clear(board.getChangeCount() === this.written + 1 ? 'restored' : 'changed');
      }
    } catch {
      if (this.request === id && this.saved) {
        this.publish('staged');
      }
    }
  }
}

export const session: PreserveSession = new PreserveSession();
