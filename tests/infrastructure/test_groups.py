"""tests/groups.py: the workflow Tests runs each test in one group, and sees a test that did not run (VC-661).

The commands run as in the workflow. Except for the first test, they run in a small project."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import groups

REPO = Path(__file__).resolve().parents[2]
TWO_TESTS = "import pytest\n@pytest.mark.parametrize('x', ['a::b', '中文'])\ndef test_it(x): pass\n"
COUNTS = {"tests/test_a.py": 2, "tests/test_b.py": 1}
TEST_A, TEST_B = "tests.test_a", "tests.test_b.TestB"


def test_each_test_file_is_in_exactly_one_group():
    planned = groups.plan(groups.collect(REPO), 3, groups.measured())
    assert len(planned) == 3 and all(planned)
    on_disk = sorted(file.relative_to(REPO).as_posix() for file in (REPO / "tests").rglob("test_*.py"))
    assert sorted(file for group in planned for file in group) == on_disk


def test_the_groups_have_about_the_same_time():
    """The measured seconds count. For a file without them, the number of its tests counts."""
    counts = {"tests/test_a.py": 1, "tests/test_b.py": 1, "tests/test_c.py": 1, "tests/test_new.py": 100}
    new = 100 * groups.SECONDS_PER_TEST
    seconds = {"tests/test_a.py": new + 30, "tests/test_b.py": new + 20, "tests/test_c.py": new + 10}
    assert groups.plan(counts, 2, seconds) == [["tests/test_a.py", "tests/test_new.py"], ["tests/test_b.py", "tests/test_c.py"]]


def test_the_measured_seconds_are_of_files_that_exist():
    assert [file for file in groups.measured() if not (REPO / file).is_file()] == []


class Project:
    def __init__(self, folder):
        self.folder = folder
        self.write("test_a", TWO_TESTS)
        self.write("test_b", "class TestB:\n    def test_it(self): pass\n")

    def write(self, name, text):
        file = self.folder / "tests" / f"{name}.py"
        file.parent.mkdir(exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def command(self, *words):
        done = subprocess.run([sys.executable, str(REPO / "tests/groups.py"), *words], cwd=self.folder,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return done.returncode, done.stdout.decode("utf-8", "replace")

    def run(self, group, total=2):
        return self.command("run", str(group), str(total), f"results/{group}/tests.xml")[0]

    def write_result(self, name, *cases, counts=COUNTS):
        """The files that a group leaves. The tests that run pytest make sure that pytest writes them like this."""
        folder = self.folder / "results" / name
        folder.mkdir(parents=True)
        (folder / groups.COUNTS).write_text(json.dumps(counts), encoding="utf-8")
        inside = "".join(f'<testcase classname="{file}" name="test_it" time="0.1" />' for file in cases)
        (folder / "tests.xml").write_text(f"<testsuites><testsuite>{inside}</testsuite></testsuites>", encoding="utf-8")

    def check(self):
        return self.command("check", "results")


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


def test_all_groups_together_run_every_test(project):
    assert [project.run(1), project.run(2)] == [0, 0]
    code, said = project.check()
    assert (code, said.strip()) == (0, "All 3 tests ran.")


def test_a_group_that_did_not_run_is_a_failure(project):
    project.write_result("1", TEST_A, TEST_A)
    code, said = project.check()
    assert code == 1
    assert "tests/test_b.py: 1 tests, but 0 ran" in said


def test_a_test_that_ran_two_times_is_a_failure(project):
    project.write_result("1", TEST_A, TEST_A)
    project.write_result("2", TEST_B, TEST_B)
    code, said = project.check()
    assert code == 1
    assert "tests/test_b.py: 1 tests, but 2 ran" in said


def test_a_skipped_test_is_a_failure(project):
    project.write("test_b", "import pytest\n@pytest.mark.skip(reason='not here')\ndef test_no(): pass\n")
    assert project.run(1, 1) == 0
    code, said = project.check()
    assert code == 1
    assert "skipped: tests.test_b test_no" in said


def test_groups_that_found_other_tests_are_a_failure(project):
    project.write_result("1", TEST_A, TEST_A)
    project.write_result("2", TEST_B, counts={**COUNTS, "tests/test_b.py": 2})
    code, said = project.check()
    assert code == 1
    assert "did not find the same tests" in said


def test_without_a_result_the_check_is_a_failure(project):
    assert project.check()[0] == 1


def test_the_options_after_the_result_file_go_to_pytest(project):
    assert project.command("run", "1", "1", "results/1/tests.xml", "-k", "TestB")[0] == 0
    code, said = project.check()
    assert code == 1
    assert "tests/test_a.py: 2 tests, but 0 ran" in said and "test_b" not in said


def test_the_seconds_of_each_file_come_from_the_results(project):
    project.write("test_b", "import time\nclass TestB:\n    def test_it(self): time.sleep(1.1)\n")
    project.run(1, 1)
    code, said = project.command("seconds", "results")
    seconds = json.loads(said)
    assert code == 0 and list(seconds) == ["tests/test_a.py", "tests/test_b.py"]
    assert seconds["tests/test_a.py"] < 1 <= seconds["tests/test_b.py"]


def test_a_failed_test_makes_its_group_fail(project):
    project.write("test_b", "def test_no(): assert False\n")
    assert project.run(1, 1) == 1


def test_a_test_file_that_pytest_cannot_read_makes_the_commands_fail(project):
    project.write("test_b", "import nothing_like_this\n")
    assert project.run(1) != 0
    assert project.check()[0] != 0


def test_the_check_that_master_needs_waits_for_all_groups():
    """The protection of master names the check "pytest". GitHub counts a skipped job as passed, so it must always run."""
    job = yaml.safe_load((REPO / ".github/workflows/tests.yml").read_text(encoding="utf-8"))["jobs"]["pytest"]
    assert (job["name"], job["needs"], job["if"]) == ("pytest", "group", "${{ !cancelled() }}")
    assert job["steps"][0]["run"] == 'test "${{ needs.group.result }}" = success'
