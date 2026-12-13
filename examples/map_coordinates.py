"""Convert a scaled screenshot point into physical screen coordinates."""

from _example_transport import example_device


def main():
    device, _ = example_device(__doc__)
    shot = device.screenshot(max_width=640)
    point = (shot.width // 2, shot.height // 2)
    physical = shot.mapper.to_physical(*point)
    print(f"Screenshot {point} -> physical {physical}")
    print("Round trip", shot.mapper.to_logical(*physical))


if __name__ == "__main__":
    main()
