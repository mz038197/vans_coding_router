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


def test_deploy_does_not_start_on_a_push():
    triggers = _load("fly-deploy.yml")["on"]
    assert "push" not in triggers


def test_deploy_starts_when_the_tests_workflow_completes_on_master():
    tests_name = _load("tests.yml")["name"]
    run = _load("fly-deploy.yml")["on"]["workflow_run"]
    assert run["workflows"] == [tests_name]
    assert run["types"] == ["completed"]
    assert run["branches"] == ["master"]


def _deploy_job() -> dict:
    return _load("fly-deploy.yml")["jobs"]["deploy"]


def test_deploy_runs_only_after_a_successful_tests_run_on_a_push():
    condition = _deploy_job()["if"]
    assert "github.event.workflow_run.conclusion == 'success'" in condition
    # A pull request from a fork can use a branch named master. Only a push counts.
    assert "github.event.workflow_run.event == 'push'" in condition
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in condition


def test_deploy_checks_out_the_commit_that_the_tests_ran_on():
    checkout = next(
        step for step in _deploy_job()["steps"] if step.get("uses", "").startswith("actions/checkout@")
    )
    assert checkout["with"]["ref"] == "${{ env.DEPLOY_SHA }}"
    assert "github.event.workflow_run.head_sha" in _deploy_job()["env"]["DEPLOY_SHA"]


def _step_index(steps: list[dict], text: str) -> int:
    return next(i for i, step in enumerate(steps) if text in step.get("run", ""))


def test_a_manual_deploy_is_still_possible_from_master():
    workflow = _load("fly-deploy.yml")
    assert "workflow_dispatch" in workflow["on"]
    condition = workflow["jobs"]["deploy"]["if"]
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/master'" in condition
    assert "github.sha" in workflow["jobs"]["deploy"]["env"]["DEPLOY_SHA"]


def test_every_deploy_first_checks_that_tests_passed_on_a_push_of_the_commit():
    workflow = _load("fly-deploy.yml")
    steps = workflow["jobs"]["deploy"]["steps"]
    gate = _step_index(steps, "actions/workflows/tests.yml/runs")
    deploy = _step_index(steps, "flyctl deploy")
    assert gate < deploy
    query = steps[gate]["run"]
    assert "head_sha=${DEPLOY_SHA}" in query
    assert "event=push" in query
    assert "status=success" in query
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}


def test_an_older_commit_does_not_deploy_after_master_moved_on():
    steps = _deploy_job()["steps"]
    tip_check = steps[_step_index(steps, "git ls-remote origin refs/heads/master")]
    deploy = steps[_step_index(steps, "flyctl deploy")]
    assert '"$tip" != "$DEPLOY_SHA"' in tip_check["run"]
    assert deploy["if"] == f"steps.{tip_check['id']}.outputs.deploy == 'true'"
