"""Measure story grouping on the machine and runtime used for release."""

from math import ceil
from statistics import median
from time import perf_counter

from patchcue.selection import group_stories
from tests.test_vnext_selection import grouping_corpus


def main():
    passed = True
    rounds = 20
    for count, budget in ((500, 100), (2000, 300)):
        rows = grouping_corpus(count)
        group_stories(rows)
        times = []
        for _ in range(rounds):
            start = perf_counter()
            group_stories(rows)
            times.append((perf_counter() - start) * 1_000)
        p95 = sorted(times)[ceil(0.95 * rounds) - 1]
        print(f"{count} stories: P50 {median(times):.1f} ms, P95 {p95:.1f} ms (target {budget} ms)")
        passed = p95 < budget and passed
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
