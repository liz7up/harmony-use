"""Count interactive elements without printing their labels."""

from collections import Counter

from _example_transport import example_device


def main():
    device, _ = example_device(__doc__)
    tree = device.ui_tree(max_elements=None)
    clickable = tree.find(clickable=True)
    print(f"{len(clickable)} clickable out of {len(tree.elements)} elements")
    counts = Counter(element.element_type for element in clickable)
    for kind, count in counts.most_common(5):
        print(kind, count)


if __name__ == "__main__":
    main()
