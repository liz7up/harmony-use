"""Wait for an exact label using the v0.4 Locator auto-wait engine."""

from _example_transport import example_device


def wait_for_text(device, label, timeout=5.0):
    loc = device.locator(text=label, exact=True)
    res = loc.wait_for(state="present", timeout_s=timeout)
    return res.match_count if res.ok else 0


if __name__ == "__main__":
    device, args = example_device(__doc__, text=True)
    count = wait_for_text(device, args.text)
    if not count:
        raise SystemExit("Timed out waiting for the label")
    print("Exact matches", count)
