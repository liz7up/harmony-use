// MIT License — foreground clipboard preservation, separate from the write-only ability.
import { UIAbility, Want } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';
import { session } from './PreserveSession';

export default class PreserveAbility extends UIAbility {
  onCreate(want: Want): void {
    session.open(want);
  }

  onNewWant(want: Want): void {
    session.open(want);
  }

  onWindowStageCreate(stage: window.WindowStage): void {
    stage.loadContent('pages/Preserve');
  }

  onDestroy(): void {
    session.clear('closed');
  }
}
