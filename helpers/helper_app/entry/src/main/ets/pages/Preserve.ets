// MIT License — show only request status, never clipboard contents.
import { common } from '@kit.AbilityKit';
import { session } from '../clipboardability/PreserveSession';

@Entry
@Component
struct Preserve {
  @StorageLink('clipStatus') status: string = '';

  private context(): common.UIAbilityContext {
    return this.getUIContext().getHostContext() as common.UIAbilityContext;
  }

  build() {
    Column({ space: 16 }) {
      Text('Harmony Use · Clipboard')
        .fontSize(22).fontWeight(FontWeight.Bold)
      if (this.status.endsWith(':ready')) {
        Text('Save one local plain-text record in memory and copy temporary text for pasting.')
          .textAlign(TextAlign.Center)
        PasteButton().onClick((event: ClickEvent, result: PasteButtonOnClickResult) => {
          if (result === PasteButtonOnClickResult.SUCCESS) {
            session.stage();
          } else {
            session.clear('denied');
          }
        })
      } else if (this.status.endsWith(':staged')) {
        Text('After checking the paste, restore the original clipboard. A newer copy will be kept. The snapshot expires two minutes after starting.')
          .textAlign(TextAlign.Center)
        Button('Restore clipboard').id('huRestore').onClick(() => { session.restore(); })
      } else if (this.status.endsWith(':restored')) {
        Text('Clipboard restored.')
      } else if (this.status.endsWith(':changed')) {
        Text('Clipboard changed. The newer contents were kept.')
      } else if (this.status.endsWith(':unsupported')) {
        Text('A single readable local plain-text record is required.')
      } else if (this.status.endsWith(':lost') || this.status.endsWith(':expired')) {
        Text('The snapshot is no longer available.')
      } else if (this.status.endsWith(':denied') || this.status.endsWith(':failed')) {
        Text('Clipboard access failed. Check the clipboard before retrying.')
      } else {
        Text('Waiting for the clipboard…')
      }
      Text('HU_CLIP:' + this.status).fontSize(12).fontColor('#586477')
      if (!this.status.endsWith(':writing') && !this.status.endsWith(':reading') &&
          !this.status.endsWith(':restoring')) {
        Button(this.status.endsWith(':staged') ? 'Discard snapshot' : 'Close')
          .id('huClose').backgroundColor('#626A78')
          .onClick(() => {
            session.clear('closed');
            this.context().terminateSelf();
          })
      }
    }
    .padding(20).width('100%').height('100%').justifyContent(FlexAlign.Center)
  }
}
