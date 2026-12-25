"""The server side of the table that the model settings page also reads (ADR 0122).

The page side is tests/presentation/web/test_portal_model_settings_tiers.mjs. The page stops a
save when, and only when, the server refuses it.
"""

import json
from pathlib import Path

import pytest

from test_auto_tier_save_checks import _Saves

TABLE = json.loads(
    (Path(__file__).parents[1] / "web" / "model_settings_tier_cases.json").read_text(encoding="utf-8")
)
CASES = TABLE["cases"]


EMPTY = [{"models": []}]


@pytest.fixture(scope="module")
def saves(tmp_path_factory):
    return _Saves(tmp_path_factory.mktemp("page_and_server"))


def _check(saves, target, case):
    if case["server"] is None:
        response = saves.save(target, case["document"])
        assert response.status_code == 200, response.text
    else:
        saves.assert_refused(target, case["document"], case["server"])


def test_the_catalog_of_the_table_is_the_catalog_of_the_server(saves):
    response = saves.client.get("/teacher/upstream-model-catalog/full", cookies=saves.cookies)
    features = {model["id"]: model["features"] for model in response.json()["models"]}
    for model in TABLE["catalog"]:
        assert features[model["id"]] == model["features"]


# Each case starts from its own stored document. With no full check, that document can have a
# selector that no provider lists now.
@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_a_sitting_save_has_the_result_of_the_table(saves, case):
    saves.choose("picked")
    assert saves.save("sitting", case.get("stored", EMPTY)).status_code == 200
    saves.choose(case["choice"])
    _check(saves, "sitting", case)


TEMPLATE_CASES = [case for case in CASES if case["choice"] == "automatic" and "stored" not in case]


@pytest.mark.parametrize("case", TEMPLATE_CASES, ids=[case["name"] for case in TEMPLATE_CASES])
def test_a_template_save_has_the_result_of_the_table(saves, case):
    assert saves.save("template", EMPTY).status_code == 200
    _check(saves, "template", case)
