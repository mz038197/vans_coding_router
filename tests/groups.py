"""The groups of the workflow Tests (.github/workflows/tests.yml).

    uv run python tests/groups.py run 2 3 results/tests.xml   run group 2 of 3. Options after that go to pytest
    python tests/groups.py check results                      make sure that all groups together ran each test once
    python tests/groups.py seconds results                    the seconds of each file, for group_seconds.json

pytest gives the test files, so a new test file goes into a group by itself.
When the groups do not end at about the same time any more, measure again:
1. Download the results of a run: gh run download <run> -p "results-*" -D results
2. Write the output of the command `seconds` to tests/group_seconds.json.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

SECONDS_PER_TEST = 0.05   # for a file that nobody measured yet
COUNTS = "counts.json"   # next to the result of a group: the tests that it found, also those of the other groups
SECONDS = Path(__file__).with_name("group_seconds.json")   # measured in the workflow. This only balances the groups


def collect(folder: Path) -> dict[str, int]:
    """Each test file, and how many tests pytest finds in it."""
    done = subprocess.run(["pytest", "--collect-only", "-qq"], cwd=folder, capture_output=True)
    said = done.stdout.decode("utf-8", "replace")
    if done.returncode:
        raise SystemExit(f"pytest cannot collect the tests:\n{ascii_only(said)}")
    return {file: int(count) for file, count in re.findall(r"^(\S+\.py): (\d+)\r?$", said, re.MULTILINE)}


def measured() -> dict[str, float]:
    return json.loads(SECONDS.read_text(encoding="utf-8"))


def plan(counts: dict[str, int], total: int, known: dict[str, float]) -> list[list[str]]:
    """Put the slowest file first into the group that has the least work."""
    seconds = {file: known.get(file, count * SECONDS_PER_TEST) for file, count in counts.items()}
    groups: list[list[str]] = [[] for _ in range(total)]
    for file in sorted(seconds, key=lambda file: (-seconds[file], file)):
        min(groups, key=lambda group: sum(seconds[other] for other in group)).append(file)
    return groups


def found_by_the_groups(results: Path) -> dict[str, int]:
    """What collect() gave in each group. Each group looks at all the tests, so all the answers must be the same."""
    found = [json.loads(file.read_text(encoding="utf-8")) for file in sorted(results.rglob(COUNTS))]
    if not found or any(counts != found[0] for counts in found):
        raise SystemExit("The groups did not find the same tests." if found else "No group has a result.")
    return found[0]


def cases_in(results: Path) -> list[ElementTree.Element]:
    return [case for file in sorted(results.rglob("*.xml")) for case in ElementTree.parse(file).iter("testcase")]


def is_in(case: ElementTree.Element, file: str) -> bool:
    """"tests.test_db" is tests/test_db.py. In a class it is "tests.test_db.TestClass"."""
    return f"{case.get('classname')}.".startswith(file.removesuffix(".py").replace("/", ".") + ".")


def problems_in(counts: dict[str, int], results: Path) -> list[str]:
    """The tests that did not run exactly one time, and the skipped tests."""
    cases = cases_in(results)
    ran = Counter(file for case in cases for file in counts if is_in(case, file))
    return ([f"{file}: {count} tests, but {ran[file]} ran" for file, count in counts.items() if ran[file] != count]
            + [f"skipped: {case.get('classname')} {case.get('name')}" for case in cases
               if case.find("skipped") is not None])


def ascii_only(text: str) -> str:
    return text.encode("ascii", "backslashreplace").decode()   # a pipe on Windows is not UTF-8 by default


def main() -> int:
    match sys.argv[1:]:
        case ["run", number, total, result, *options]:
            counts = collect(Path.cwd())
            files = plan(counts, int(total), measured())[int(number) - 1]
            Path(result).parent.mkdir(parents=True, exist_ok=True)
            Path(result).with_name(COUNTS).write_text(json.dumps(counts), encoding="utf-8")
            return subprocess.run(["pytest", "-q", "-rs", f"--junitxml={result}", *options, *files]).returncode
        case ["seconds", results]:
            cases = cases_in(Path(results))
            print(json.dumps({file: round(sum(float(case.get("time")) for case in cases if is_in(case, file)), 1)
                              for file in sorted(found_by_the_groups(Path(results)))}, indent=0))
            return 0
        case ["check", results]:
            counts = found_by_the_groups(Path(results))
            problems = problems_in(counts, Path(results))
            print(ascii_only("\n".join(problems)) if problems else f"All {sum(counts.values())} tests ran.")
            return 1 if problems else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
