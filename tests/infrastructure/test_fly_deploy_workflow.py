"""Contract tests for the Fly deploy workflow (VC-258, VC-661).

No tests run after a merge. A deploy to production first makes sure that the pull request passed the Tests
workflow with the same files. Without that, nothing deploys. tests/infrastructure/test_check_tested.py has the rules.
"""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _load(name: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    # PyYAML reads the bare key "on" as the boolean True.
    data["on"] = data.pop(True)
    return data


def _deploy_job() -> dict:
    return _load("fly-deploy.yml")["jobs"]["deploy"]


def _step(text: str) -> tuple[int, dict]:
    """Return the index and the step of the deploy job whose script contains text."""
    for index, step in enumerate(_deploy_job()["steps"]):
        if text in step.get("run", ""):
            return index, step
    raise AssertionError(f"No deploy step runs {text!r}.")


def test_deploy_starts_on_a_push_to_master_and_by_hand():
    triggers = _load("fly-deploy.yml")["on"]
    assert triggers == {"push": {"branches": ["master"]}, "workflow_dispatch": None}


def test_a_manual_deploy_is_possible_only_from_master():
    assert _deploy_job()["if"] == "github.ref == 'refs/heads/master'"


def test_the_tests_run_for_each_pull_request_and_not_after_the_merge():
    assert _load("tests.yml")["on"] == {"pull_request": None}


def test_deploy_checks_out_the_commit_that_it_checks():
    job = _deploy_job()
    checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ env.DEPLOY_SHA }}"
    assert job["env"]["DEPLOY_SHA"] == "${{ github.sha }}"


def test_every_deploy_first_checks_that_the_pull_request_passed():
    check, step = _step("check_tested.py")
    deploy, _ = _step("flyctl deploy")
    assert check < deploy
    assert step["run"] == 'python3 scripts/check_tested.py "$DEPLOY_SHA"'
    # A condition or "continue-on-error" could let a deploy go on without the check.
    assert not {"if", "continue-on-error"} & step.keys()


def test_the_workflow_can_read_the_facts_and_nothing_more():
    assert _load("fly-deploy.yml")["permissions"] == {"contents": "read", "actions": "read", "pull-requests": "read"}


def test_an_older_commit_does_not_deploy_after_master_moved_on():
    _, tip_check = _step("git ls-remote origin refs/heads/master")
    _, deploy = _step("flyctl deploy")
    assert '"$tip" != "$DEPLOY_SHA"' in tip_check["run"]
    assert deploy["if"] == f"steps.{tip_check['id']}.outputs.deploy == 'true'"
