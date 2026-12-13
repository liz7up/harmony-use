"""Compare two read-only L0 runs in memory, including clipboard metadata checks."""

from _example_transport import example_device

from harmony_use.probe import diff_reports, format_diff, run_probes


def main():
    device, _ = example_device(__doc__)
    before = run_probes(device, max_level="L0")
    after = run_probes(device, max_level="L0")
    print(format_diff(diff_reports(before, after)))
    for result in after.results:
        print(result.probe_id, result.status)


if __name__ == "__main__":
    main()
