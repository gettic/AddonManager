"""Runs the same tests as "python -m unittest discover -s tests -t .", several test
classes at a time (most tests wait for a window or a local server, so one after another
takes minutes). From AddonManager/:

    python -m tests.run_parallel [--jobs 6] [--xvfb]

Each class runs in its own Python process; with --xvfb (Linux) also on its own virtual
screen, so windows never share a screen or clipboard. Fails if any test fails, or if the
number of tests that ran is not the number discover finds."""

import argparse
import collections
import concurrent.futures
import re
import subprocess
import sys
import time
import unittest

FIRST_SCREEN = 100   # each class gets its own screen number: xvfb-run -a can clash


def find_classes():
    """{"tests.test_x.SomeTests": number of tests}; stops if a test file can't load."""
    loader = unittest.TestLoader()
    suite = loader.discover("tests", top_level_dir=".")
    if loader.errors:
        sys.exit("\n".join(loader.errors))
    counts = collections.Counter()
    todo = [suite]
    while todo:
        for item in todo.pop():
            if isinstance(item, unittest.TestSuite):
                todo.append(item)
            else:
                counts[f"{type(item).__module__}.{type(item).__qualname__}"] += 1
    return counts


def run_class(name, screen):
    """(exit code, tests run or None, skipped, seconds, output)"""
    cmd = [sys.executable, "-m", "unittest", name]
    if screen is not None:
        cmd = ["xvfb-run", "-n", str(screen)] + cmd
    start = time.monotonic()
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    ran = re.findall(r"^Ran (\d+) tests? in ", done.stdout, re.M)
    skipped = re.findall(r"^(?:OK|FAILED) \(.*?skipped=(\d+)", done.stdout, re.M)
    return (done.returncode, int(ran[-1]) if ran else None,
            int(skipped[-1]) if skipped else 0, time.monotonic() - start, done.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--jobs", type=int, default=6, help="classes at a time")
    parser.add_argument("--xvfb", action="store_true",
                        help="a virtual screen for each class (Linux)")
    args = parser.parse_args()

    start = time.monotonic()
    classes = find_classes()
    failed, total_ran, total_skipped = [], 0, 0
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        # The classes with the most tests first, so no long one is left for the end.
        jobs = {pool.submit(run_class, name, FIRST_SCREEN + i if args.xvfb else None): name
                for i, (name, _count) in enumerate(classes.most_common())}
        for job in concurrent.futures.as_completed(jobs):
            name = jobs[job]
            code, ran, skipped, seconds, output = job.result()
            total_ran += ran or 0
            total_skipped += skipped
            # Python 3.12+: exit code 5 = every test in the class was skipped.
            ok = ran == classes[name] and (code == 0 or (code == 5 and skipped == ran))
            print(f"{'ok    ' if ok else 'FAILED'} {seconds:5.1f} s  {name}: "
                  f"{ran} of {classes[name]} tests, {skipped} skipped", flush=True)
            if not ok:
                failed.append(name)
                print(output, flush=True)

    print(f"\nRan {total_ran} of {classes.total()} tests in {time.monotonic() - start:.0f} s "
          f"({total_skipped} skipped, {len(classes)} classes, {args.jobs} at a time)")
    if failed:
        print("FAILED: " + ", ".join(sorted(failed)))
    return 1 if failed or total_ran != classes.total() else 0


if __name__ == "__main__":
    sys.exit(main())
