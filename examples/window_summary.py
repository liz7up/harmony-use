"""Summarize visible and focused windows separately on each display."""

from _example_transport import example_device


def main():
    device, _ = example_device(__doc__)
    windows = device.windows()
    for display in device.displays():
        visible = [
            w for w in windows if w.visible and w.display_id == display.display_id
        ]
        focused = sum(w.focused for w in visible)
        print(
            f"Display {display.display_id} | visible {len(visible)} | focused {focused}"
        )


if __name__ == "__main__":
    main()
