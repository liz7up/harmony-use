"""Locate one clickable label with Locator and preview a verified click."""

from _example_transport import example_device


def main():
    device, args = example_device(__doc__, text=True)
    preview = device.locator(text=args.text, exact=True).click(timeout_s=5.0)
    print("Preview only", preview.to_dict())


if __name__ == "__main__":
    main()
