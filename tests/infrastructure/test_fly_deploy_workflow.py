"""Contract tests for the Fly deploy workflow (VC-258).

A deploy to production must wait for the Tests workflow on the same commit.
When the tests fail, nothing deploys.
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


def test_deploy_does_not_start_on_a_push():
    triggers = _load("fly-deploy.yml")["on"]
    assert "push" not in triggers


def test_deploy_starts_when_the_tests_workflow_completes_on_master():
    tests_name = _load("tests.yml")["name"]
    run = _load("fly-deploy.yml")["on"]["workflow_run"]
    assert run["workflows"] == [tests_name]
    assert run["types"] == ["completed"]
    assert run["branches"] == ["master"]


def test_deploy_runs_only_after_a_successful_tests_run_on_a_push():
    condition = _deploy_job()["if"]
    assert "github.event.workflow_run.conclusion == 'success'" in condition
    # A pull request from a fork can use a branch named master. Only a push counts.
    assert "github.event.workflow_run.event == 'push'" in condition
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in condition


def test_deploy_checks_out_the_commit_that_the_tests_ran_on():
    job = _deploy_job()
    checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ env.DEPLOY_SHA }}"
    assert "github.event.workflow_run.head_sha" in job["env"]["DEPLOY_SHA"]


def test_a_manual_deploy_is_still_possible_from_master():
    assert "workflow_dispatch" in _load("fly-deploy.yml")["on"]
    job = _deploy_job()
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/master'" in job["if"]
    assert "github.sha" in job["env"]["DEPLOY_SHA"]


def test_every_deploy_first_checks_that_tests_passed_on_a_push_of_the_commit():
    gate, gate_step = _step("actions/workflows/tests.yml/runs")
    deploy, _ = _step("flyctl deploy")
    assert gate < deploy
    query = gate_step["run"]
    assert "head_sha=${DEPLOY_SHA}" in query
    assert "event=push" in query
    assert "status=success" in query


def test_the_workflow_can_read_test_runs_and_nothing_more():
    assert _load("fly-deploy.yml")["permissions"] == {"contents": "read", "actions": "read"}


def test_an_older_commit_does_not_deploy_after_master_moved_on():
    _, tip_check = _step("git ls-remote origin refs/heads/master")
    _, deploy = _step("flyctl deploy")
    assert '"$tip" != "$DEPLOY_SHA"' in tip_check["run"]
    assert deploy["if"] == f"steps.{tip_check['id']}.outputs.deploy == 'true'"
