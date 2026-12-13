"""Locate one clickable label and preview a click after resolving its ref again."""

from _example_transport import example_device


def main():
    device, args = example_device(__doc__, text=True)
    tree = device.ui_tree(max_elements=None)
    matches = tree.find(text=args.text, exact=True, clickable=True)
    if len(matches) != 1:
        raise SystemExit(f"Expected one clickable match, found {len(matches)}")
    preview = device.click_element(ref=matches[0].ref)
    print("Preview only", preview.detail)


if __name__ == "__main__":
    main()
