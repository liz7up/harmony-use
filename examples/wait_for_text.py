"""Poll fresh layouts until an exact label appears or the time budget expires."""

import time

from _example_transport import example_device


def wait_for_text(device, label, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        tree = device.ui_tree(max_elements=None, update_refs=False)
        matches = tree.find(text=label, exact=True)
        if matches:
            return len(matches)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 0
        time.sleep(min(0.4, remaining))


if __name__ == "__main__":
    device, args = example_device(__doc__, text=True)
    count = wait_for_text(device, args.text)
    if not count:
        raise SystemExit("Timed out waiting for the label")
    print("Exact matches", count)
