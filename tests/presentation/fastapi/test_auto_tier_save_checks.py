"""Save checks for Auto Tiers and the selector shelf (ADR-0037, ADR-0122, #69).

Every rule is checked on both saves: the Session Chat Language Models of a sitting on
Automatic Models (PATCH) and the teacher's Router Model Template (PUT). A sitting on Picked
Models, or with no choice stored, gets only the shape check and the check of a new selector id.
A refused save answers 400 with a readable ``detail`` and leaves the stored document as it was.
"""

import asyncio

import pytest

from test_session_chat_language_models_editor import (
    _catalog_gateway,
    _classroom_providers,
    _client,
    _owner_session,
    _portal_cookie,
)

JEV = "openrouter@typesafe/jev-1.14"
LIGHT = "ollama_cloud@light:cloud"
STRONG = "ollama_cloud@strong:cloud"
IMAGE = "openrouter@google/image-1"
OLLAMA_DECISION = "ollama_cloud@clef:27b-cloud"
OLLAMA_CHAT = "ollama_cloud@minimax-m3:cloud"
OLLAMA_UNCLASSIFIED = "ollama_cloud@unknown:1b-cloud"
SELECTOR_REFUSED = "「誰來判斷」只接受 OpenRouter 或 Ollama Cloud 的決策模型"


def _tier(tier_id, name, description="描述"):
    return {"id": tier_id, "name": name, "description": description}


TWO_TIERS = [_tier("t-light", "輕量", "語法小問題"), _tier("t-strong", "困難", "跨檔案除錯")]


def _document(*, tiers=None, selector=None, models=None):
    provider = {"name": "VCRouter", "vendor": "customendpoint"}
    if tiers is not None:
        provider["autoTiers"] = tiers
    if selector is not None:
        provider["selectorShelf"] = selector
    provider["models"] = (
        models
        if models is not None
        else [
            {"id": LIGHT, "name": "light", "autoTier": "t-light"},
            {"id": STRONG, "name": "strong", "autoTier": "t-strong"},
        ]
    )
    return [provider]


class _Saves:
    """One teacher with an automatic sitting and a template, and a catalog with a decision model of two providers."""

    def __init__(self, tmp_path):
        gateway = _catalog_gateway()
        gateway.gateways["openrouter"].models_by_modality = {
            "decisions": {"object": "list", "data": [{"id": "typesafe/jev-1.14", "name": "Jev"}]},
        }
        gateway.gateways["ollama_cloud"].models_response = {
            "object": "list",
            "data": [
                {"id": "clef:27b", "name": "clef", "capabilities": ["decision"]},
                {"id": "minimax-m3:cloud", "name": "minimax-m3", "capabilities": ["completion"]},
                {"id": "unknown:1b", "name": "unknown"},
            ],
        }
        self.client, self.repo, _ = _client(
            tmp_path, llm_gateway=gateway, providers=_classroom_providers()
        )
        teacher, klass, session = _owner_session(self.repo)
        self.cookies = _portal_cookie(self.repo, teacher["id"])
        self.class_id = klass["id"]
        self.session_id = session["id"]
        self.session_url = f"/teacher/classes/{klass['id']}/sessions/{session['id']}"
        self.choose("automatic")

    def patch(self, **body):
        return self.client.patch(self.session_url, cookies=self.cookies, json=body)

    def choose(self, choice):
        """Store a Classroom Model Choice; None is an old sitting that has none."""
        with self.repo._connect() as conn:
            conn.execute(
                self.repo._sql("UPDATE class_sessions SET classroom_model_choice = ? WHERE id = ?"),
                (choice, self.session_id),
            )

    def store(self, document):
        """Put a document in the sitting without the checks of a save."""
        self.repo.update_class_session(self.class_id, self.session_id, session_chat_language_models=document)

    def save(self, target, document):
        if target == "sitting":
            return self.client.patch(
                self.session_url,
                cookies=self.cookies,
                json={"session_chat_language_models": document},
            )
        return self.client.put(
            "/teacher/router-model-template",
            cookies=self.cookies,
            json={"router_model_template": document},
        )

    def stored(self, target):
        if target == "sitting":
            return self.client.get(self.session_url, cookies=self.cookies).json()[
                "session_chat_language_models"
            ]
        return self.client.get("/teacher/router-model-template", cookies=self.cookies).json()

    def assert_refused(self, target, document, reason):
        before = self.stored(target)
        response = self.save(target, document)
        assert response.status_code == 400, response.text
        assert reason in response.json()["detail"]
        assert self.stored(target) == before


TARGETS = pytest.mark.parametrize("target", ["sitting", "template"])


@TARGETS
@pytest.mark.parametrize("count", [1, 7])
def test_tier_count_outside_two_to_six_is_refused(tmp_path, target, count):
    saves = _Saves(tmp_path)
    tiers = [_tier(f"t{i}", f"層{i}") for i in range(count)]

    saves.assert_refused(
        target, _document(tiers=tiers, models=[]), "難度數量必須是 2 到 6 個"
    )


@TARGETS
@pytest.mark.parametrize(
    ("tiers", "reason"),
    [
        ([_tier("a", "同名"), _tier("b", "同名")], "難度名稱「同名」重複"),
        ([_tier("a", "字" * 21), _tier("b", "短")], "難度名稱不可超過 20 字"),
        ([_tier("a", "   "), _tier("b", "短")], "難度名稱不可空白"),
        ([_tier("a", "空", "  "), _tier("b", "短")], "難度「空」的難度說明不可空白"),
        ([_tier("a", "長", "字" * 301), _tier("b", "短")], "難度「長」的難度說明不可超過 300 字"),
    ],
)
def test_tier_names_and_descriptions_are_checked(tmp_path, target, tiers, reason):
    saves = _Saves(tmp_path)

    saves.assert_refused(target, _document(tiers=tiers, models=[]), reason)


@TARGETS
def test_limits_are_inclusive_and_a_document_without_tiers_is_legal(tmp_path, target):
    saves = _Saves(tmp_path)
    six = [_tier(f"t{i}", f"{i}" + "字" * 19, "字" * 300) for i in range(6)]

    assert saves.save(target, _document(tiers=six, models=[])).status_code == 200
    assert saves.save(target, _document(tiers=[], models=[])).status_code == 200
    assert saves.save(target, _document(models=[{"id": LIGHT, "name": "light"}])).status_code == 200


@TARGETS
def test_a_model_tier_must_be_a_tier_of_this_document(tmp_path, target):
    saves = _Saves(tmp_path)
    models = [{"id": LIGHT, "name": "light", "autoTier": "t-elsewhere"}]

    saves.assert_refused(
        target, _document(tiers=TWO_TIERS, models=models), f"Model ID {LIGHT} 的難度不存在"
    )


@TARGETS
def test_renaming_a_tier_keeps_its_model_ids_on_it(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, _document(tiers=TWO_TIERS, selector=[JEV])).status_code == 200
    renamed = [_tier("t-light", "入門", "語法小問題"), TWO_TIERS[1]]

    response = saves.save(target, _document(tiers=renamed, selector=[JEV]))

    assert response.status_code == 200, response.text
    stored = saves.stored(target)[0]
    assert [tier["name"] for tier in stored["autoTiers"]] == ["入門", "困難"]
    assert [m["autoTier"] for m in stored["models"]] == ["t-light", "t-strong"]


@TARGETS
def test_deleting_a_tier_that_still_holds_a_model_id_is_refused(tmp_path, target):
    saves = _Saves(tmp_path)
    three = [*TWO_TIERS, _tier("t-mid", "一般")]
    assert saves.save(target, _document(tiers=three)).status_code == 200

    saves.assert_refused(
        target,
        _document(tiers=[TWO_TIERS[0], three[2]]),
        f"難度「困難」還有 Model ID，不能刪除：{STRONG}",
    )
    moved = [
        {"id": LIGHT, "name": "light", "autoTier": "t-light"},
        {"id": STRONG, "name": "strong", "autoTier": "t-mid"},
    ]
    assert saves.save(target, _document(tiers=[TWO_TIERS[0], three[2]], models=moved)).status_code == 200


@TARGETS
def test_with_a_selector_every_text_shelf_model_id_needs_a_tier(tmp_path, target):
    saves = _Saves(tmp_path)
    models = [
        {"id": LIGHT, "name": "light", "autoTier": "t-light"},
        {"id": STRONG, "name": "strong"},
        {"id": IMAGE, "name": "image", "imageShelf": True},
    ]

    saves.assert_refused(
        target,
        _document(tiers=TWO_TIERS, selector=[JEV], models=models),
        f"選了「誰來判斷」時，每個對話模型都要有難度：{STRONG}",
    )
    assert saves.save(target, _document(tiers=TWO_TIERS, models=models)).status_code == 200


@TARGETS
def test_a_newly_checked_text_model_id_gets_no_tier(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, _document(tiers=TWO_TIERS)).status_code == 200
    added = [
        {"id": LIGHT, "name": "light", "autoTier": "t-light"},
        {"id": STRONG, "name": "strong", "autoTier": "t-strong"},
        {"id": "ollama_cloud@new:cloud", "name": "new"},
    ]

    assert saves.save(target, _document(tiers=TWO_TIERS, models=added)).status_code == 200

    assert "autoTier" not in saves.stored(target)[0]["models"][2]


@TARGETS
def test_moving_a_tiered_model_id_to_the_image_shelf_clears_its_tier(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, _document(tiers=TWO_TIERS)).status_code == 200
    moved = [
        {"id": LIGHT, "name": "light", "autoTier": "t-light"},
        {"id": STRONG, "name": "strong", "autoTier": "t-strong", "imageShelf": True},
    ]

    assert saves.save(target, _document(tiers=TWO_TIERS, models=moved)).status_code == 200

    stored = saves.stored(target)[0]["models"][1]
    assert stored["imageShelf"] is True
    assert "autoTier" not in stored


@TARGETS
@pytest.mark.parametrize(
    "other",
    ["openrouter@minimax/minimax-m3", OLLAMA_CHAT, OLLAMA_UNCLASSIFIED, "openai@gpt-4o-mini-tts"],
)
def test_a_new_selector_id_must_be_a_decision_model_of_the_catalog(tmp_path, target, other):
    saves = _Saves(tmp_path)

    saves.assert_refused(
        target,
        _document(tiers=TWO_TIERS, selector=[other]),
        f"{SELECTOR_REFUSED}：{other}",
    )


@TARGETS
def test_a_decision_model_can_be_on_the_selector_shelf_and_the_decision_shelf(tmp_path, target):
    saves = _Saves(tmp_path)
    models = [
        {"id": LIGHT, "name": "light", "autoTier": "t-light"},
        {"id": STRONG, "name": "strong", "autoTier": "t-strong"},
        {"id": JEV, "name": "jev", "decisionShelf": True},
    ]
    both = saves.save(target, _document(tiers=TWO_TIERS, selector=[JEV], models=models))
    assert both.status_code == 200, both.text
    stored = saves.stored(target)[0]
    assert stored["selectorShelf"] == [JEV]
    assert stored["models"][2]["decisionShelf"] is True


@TARGETS
def test_the_selector_shelf_takes_a_decision_model_of_ollama_cloud(tmp_path, target):
    saves = _Saves(tmp_path)

    response = saves.save(target, _document(tiers=TWO_TIERS, selector=[OLLAMA_DECISION, JEV]))

    assert response.status_code == 200, response.text
    assert saves.stored(target)[0]["selectorShelf"] == [OLLAMA_DECISION, JEV]


@TARGETS
def test_a_stored_selector_id_survives_a_catalog_that_no_longer_lists_it(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, _document(tiers=TWO_TIERS, selector=[JEV])).status_code == 200
    saves.client.app.state.portal_use_case._upstream_catalog._snapshots.clear()

    renamed = [_tier("t-light", "入門", "語法小問題"), TWO_TIERS[1]]
    assert saves.save(target, _document(tiers=renamed, selector=[JEV])).status_code == 200
    saves.assert_refused(
        target,
        _document(tiers=renamed, selector=[JEV, "openrouter@typesafe/jev-2"]),
        f"{SELECTOR_REFUSED}：openrouter@typesafe/jev-2",
    )


def test_a_new_selector_id_is_accepted_from_the_last_list_when_a_provider_cannot_be_read(tmp_path):
    saves = _Saves(tmp_path)
    portal = saves.client.app.state.portal_use_case
    assert OLLAMA_DECISION in {item["id"] for item in portal._upstream_catalog.read_all()["models"]}

    async def refused(*, output_modalities=None):
        raise ValueError("list not readable")

    portal._llm_gateway.gateways["ollama_cloud"].models = refused
    asyncio.run(portal.fill_upstream_model_catalog())
    assert "ollama_cloud" in portal._upstream_catalog.read_all()["unread_providers"]

    response = saves.save("sitting", _document(tiers=TWO_TIERS, selector=[OLLAMA_DECISION]))

    assert response.status_code == 200, response.text


NOT_AUTOMATIC = pytest.mark.parametrize("choice", ["picked", None])
UNTIERED = [
    {"id": LIGHT, "name": "light", "autoTier": "t-light"},
    {"id": STRONG, "name": "strong"},
]


@NOT_AUTOMATIC
def test_a_sitting_that_is_not_automatic_saves_unfinished_tiers_and_keeps_them(tmp_path, choice):
    saves = _Saves(tmp_path)
    saves.choose(choice)
    unfinished = [
        # A text model with no tier, or on a tier that is gone.
        _document(tiers=TWO_TIERS, selector=[JEV], models=UNTIERED),
        _document(tiers=TWO_TIERS, models=[{"id": LIGHT, "name": "light", "autoTier": "t-gone"}]),
        # Tiers that the teacher did not finish before the change to Picked Models.
        _document(tiers=[_tier("a", "", "")], selector=[JEV], models=[]),
        _document(tiers=[_tier("a", "同名"), _tier("b", "同名")], models=[]),
    ]

    for document in unfinished:
        response = saves.save("sitting", document)

        assert response.status_code == 200, response.text
        sent, stored = document[0], saves.stored("sitting")[0]
        assert stored["autoTiers"] == sent["autoTiers"]
        assert stored.get("selectorShelf") == sent.get("selectorShelf")
        assert [m.get("autoTier") for m in stored["models"]] == [m.get("autoTier") for m in sent["models"]]
    assert saves.client.get(saves.session_url, cookies=saves.cookies).json()["classroom_model_choice"] == choice


@NOT_AUTOMATIC
def test_a_chat_model_cannot_become_a_selector_through_a_different_choice(tmp_path, choice):
    saves = _Saves(tmp_path)
    saves.choose(choice)
    document = _document(tiers=TWO_TIERS, selector=[OLLAMA_CHAT])
    before = _sitting_state(saves)

    refused = saves.patch(session_chat_language_models=document)

    assert refused.status_code == 400
    assert refused.json()["detail"] == f"{SELECTOR_REFUSED}：{OLLAMA_CHAT}"
    assert _sitting_state(saves) == before
    assert saves.patch(classroom_model_choice="automatic").status_code == 200
    assert "selectorShelf" not in _sitting_state(saves)[1][0]


@NOT_AUTOMATIC
def test_a_stored_selector_that_cannot_judge_stays_under_every_choice(tmp_path, choice):
    saves = _Saves(tmp_path)
    saves.choose(choice)
    document = _document(tiers=TWO_TIERS, selector=[OLLAMA_CHAT])
    saves.store(document)

    assert saves.patch(session_chat_language_models=document).status_code == 200
    assert saves.patch(classroom_model_choice="automatic").status_code == 200
    assert saves.patch(session_chat_language_models=document).status_code == 200

    assert _sitting_state(saves)[1][0]["selectorShelf"] == [OLLAMA_CHAT]


@pytest.mark.parametrize("choice", ["automatic", "picked", None])
@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"tiers": {"id": "a"}}, "難度格式錯誤"),
        ({"tiers": ["a", "b"]}, "難度格式錯誤"),
        ({"tiers": [{"name": "甲", "description": "描述"}, _tier("b", "乙")]}, "難度缺少 id"),
        ({"tiers": [_tier("a", "甲"), _tier("a", "乙")]}, "難度 id「a」重複"),
        ({"tiers": [_tier("a", 5), _tier("b", "乙")]}, "難度名稱不可空白"),
        ({"tiers": [_tier("a", "甲", ["x"]), _tier("b", "乙")]}, "難度「甲」的難度說明不可空白"),
        ({"selector": JEV}, "「誰來判斷」格式錯誤"),
        ({"selector": [5]}, "「誰來判斷」格式錯誤"),
        ({"tiers": TWO_TIERS, "models": [{"id": LIGHT, "autoTier": ["t-light"]}]}, f"Model ID {LIGHT} 的難度不存在"),
    ],
)
def test_a_malformed_tier_or_selector_field_is_refused_for_each_choice(tmp_path, choice, fields, reason):
    saves = _Saves(tmp_path)
    saves.choose(choice)

    saves.assert_refused("sitting", _document(**{"models": [], **fields}), reason)


@pytest.mark.parametrize("stored", ["automatic", "picked", None])
def test_a_document_is_checked_by_the_choice_of_the_same_request(tmp_path, stored):
    saves = _Saves(tmp_path)
    saves.choose(stored)
    document = _document(tiers=TWO_TIERS, selector=[JEV], models=UNTIERED)
    before = _sitting_state(saves)

    refused = saves.patch(classroom_model_choice="automatic", session_chat_language_models=document)

    assert refused.status_code == 400
    assert refused.json()["detail"] == f"選了「誰來判斷」時，每個對話模型都要有難度：{STRONG}"
    assert _sitting_state(saves) == before

    accepted = saves.patch(classroom_model_choice="picked", session_chat_language_models=document)

    assert accepted.status_code == 200, accepted.text
    assert _sitting_state(saves)[0] == "picked"


def _sitting_state(saves):
    session = saves.client.get(saves.session_url, cookies=saves.cookies).json()
    return session["classroom_model_choice"], session["session_chat_language_models"]


def test_one_patch_saves_the_mode_and_the_document_together(tmp_path):
    """儲存 of the settings page sends Classroom Model Choice and the document in one PATCH (#76)."""
    saves = _Saves(tmp_path)
    assert saves.client.patch(
        saves.session_url, cookies=saves.cookies, json={"classroom_model_choice": "automatic"}
    ).status_code == 200

    response = saves.client.patch(
        saves.session_url,
        cookies=saves.cookies,
        json={
            "classroom_model_choice": "picked",
            "session_chat_language_models": _document(tiers=TWO_TIERS, selector=[JEV]),
        },
    )

    assert response.status_code == 200, response.text
    choice, document = _sitting_state(saves)
    assert choice == "picked"
    assert document[0]["selectorShelf"] == [JEV]
    assert [m["id"] for m in document[0]["models"]] == [LIGHT, STRONG]


def test_a_refused_document_leaves_the_mode_unchanged_too(tmp_path):
    saves = _Saves(tmp_path)
    assert saves.client.patch(
        saves.session_url,
        cookies=saves.cookies,
        json={
            "classroom_model_choice": "automatic",
            "session_chat_language_models": _document(tiers=TWO_TIERS),
        },
    ).status_code == 200
    before = _sitting_state(saves)

    response = saves.client.patch(
        saves.session_url,
        cookies=saves.cookies,
        json={
            "classroom_model_choice": "picked",
            "session_chat_language_models": _document(
                tiers={"a": "不是清單"}, models=[]
            ),
        },
    )

    assert response.status_code == 400
    assert "難度格式錯誤" in response.json()["detail"]
    assert _sitting_state(saves) == before
