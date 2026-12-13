"""Inspect a phone without saving its pixels or printing UI text."""

from _example_transport import example_device


def main():
    device, args = example_device(__doc__)
    info = device.info()
    print(f"{info.model} | {info.os_name} | API {info.api_version}")
    shot = device.screenshot(max_width=320)
    if not (shot.data.startswith(b"\xff\xd8") and shot.data.endswith(b"\xff\xd9")):
        raise SystemExit("Incomplete JPEG")
    print(
        f"Display {shot.physical_width}x{shot.physical_height} | preview {shot.width}x{shot.height}"
    )
    tree = device.ui_tree(max_elements=50)
    print(
        f"UI elements {len(tree.elements)} (limit 50) | clickable {len(tree.find(clickable=True))}"
    )
    print("Offline sample" if args.dry_run else "Live read-only capture")


if __name__ == "__main__":
    main()
