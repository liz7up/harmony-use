// MIT License — harmony-use probe surface.
//
// Every observable is plain Text visible in the accessibility tree with a stable
// PROBE_* prefix, so `harmony-use probe --level L1` can verify injection channels
// end-to-end without any private debug interface:
//   PROBE_CLICK_COUNT:<n>   inside the click target button itself
//   PROBE_MOUSE:btn=<name>(<num>) act=<name>   last mouse event on the mouse pad
//   PROBE_HOVER:<yes|no>    hover state of the hover pad
//   PROBE_KEY:code=<num>    last key-down code received by the key pad
//   PROBE_TEXT:<content>    mirror of the TextInput content
//   PROBE_INPUT             TextInput placeholder marker
//   PROBE_ITEM_<00..99>     scrollable list rows

@Entry
@Component
struct Index {
  @State clickCount: number = 0;
  @State mouseInfo: string = 'none';
  @State hoverState: string = 'no';
  @State keyInfo: string = 'none';
  @State inputContent: string = '';
  @State items: number[] = [];

  aboutToAppear(): void {
    const arr: number[] = [];
    for (let i = 0; i < 100; i++) {
      arr.push(i);
    }
    this.items = arr;
  }

  private mouseButtonName(button: MouseButton): string {
    if (button === MouseButton.Left) {
      return 'left';
    }
    if (button === MouseButton.Right) {
      return 'right';
    }
    if (button === MouseButton.Middle) {
      return 'middle';
    }
    return 'other';
  }

  private mouseActionName(action: MouseAction): string {
    if (action === MouseAction.Press) {
      return 'press';
    }
    if (action === MouseAction.Release) {
      return 'release';
    }
    if (action === MouseAction.Move) {
      return 'move';
    }
    if (action === MouseAction.Hover) {
      return 'hover';
    }
    return 'other';
  }

  build() {
    Column({ space: 8 }) {
      Text('harmony-use probe surface')
        .fontSize(14)
        .fontColor('#888888')
        .margin({ top: 8 })

      Button(`PROBE_CLICK_COUNT:${this.clickCount}`, { type: ButtonType.Normal })
        .width('88%')
        .height(48)
        .fontSize(16)
        .onClick(() => {
          this.clickCount += 1;
        })

      Text(`PROBE_MOUSE:${this.mouseInfo}`)
        .width('88%')
        .height(56)
        .textAlign(TextAlign.Center)
        .backgroundColor('#FFECEFF1')
        .borderRadius(8)
        .onMouse((event: MouseEvent) => {
          if (event.action === MouseAction.Press) {
            this.mouseInfo =
              `btn=${this.mouseButtonName(event.button)}(${event.button}) act=press`;
          }
        })

      Text(`PROBE_HOVER:${this.hoverState}`)
        .width('88%')
        .height(48)
        .textAlign(TextAlign.Center)
        .backgroundColor('#FFE3F2FD')
        .borderRadius(8)
        .onHover((isHover: boolean) => {
          this.hoverState = isHover ? 'yes' : 'no';
        })

      Text(`PROBE_KEY:${this.keyInfo}`)
        .width('88%')
        .height(48)
        .textAlign(TextAlign.Center)
        .backgroundColor('#FFFFF3E0')
        .borderRadius(8)
        .focusable(true)
        .focusOnTouch(true)
        .defaultFocus(true)
        .onKeyEvent((event: KeyEvent) => {
          if (event.type === KeyType.Down) {
            this.keyInfo = `code=${event.keyCode}`;
          }
        })

      TextInput({ placeholder: 'PROBE_INPUT' })
        .width('88%')
        .height(44)
        .onChange((value: string) => {
          this.inputContent = value;
        })

      Text(`PROBE_TEXT:${this.inputContent}`)
        .width('88%')
        .height(32)
        .fontSize(14)
        .backgroundColor('#FFF5F5F5')
        .borderRadius(6)

      List({ space: 2 }) {
        ForEach(this.items, (item: number) => {
          ListItem() {
            Text(`PROBE_ITEM_${item.toString().padStart(2, '0')}`)
              .width('100%')
              .height(34)
              .fontSize(13)
              .textAlign(TextAlign.Center)
              .backgroundColor(item % 2 === 0 ? '#FFFAFAFA' : '#FFF0F0F0')
          }
        }, (item: number) => `probe-item-${item}`)
      }
      .width('88%')
      .layoutWeight(1)
      .margin({ bottom: 8 })
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#FFFFFFFF')
  }
}
