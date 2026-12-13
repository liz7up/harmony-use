// MIT License — harmony-use probe helper: hosts the deterministic probe surface.
import { AbilityConstant, UIAbility, Want } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';
import { hilog } from '@kit.PerformanceAnalysisKit';

export default class EntryAbility extends UIAbility {
  onCreate(want: Want, launchParam: AbilityConstant.LaunchParam): void {
    hilog.info(0x0FA0, 'HUProbe', 'EntryAbility onCreate');
  }

  onWindowStageCreate(windowStage: window.WindowStage): void {
    windowStage.loadContent('pages/Index', (err) => {
      if (err.code) {
        hilog.error(0x0FA0, 'HUProbe', `loadContent failed: ${JSON.stringify(err)}`);
        return;
      }
      hilog.info(0x0FA0, 'HUProbe', 'loadContent succeeded');
    });
  }
}
