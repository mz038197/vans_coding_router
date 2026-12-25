"""Which models each feature lists and accepts, for old and new model documents (ADR 0121)."""

from __future__ import annotations

import json

import pytest

from model_document_world import KINDS, TEXT_SHELF, ModelDocumentWorld
from voice_conversation_fakes import VoiceWorld, read_failure


@pytest.fixture
def world(tmp_path):
    return ModelDocumentWorld(tmp_path)


def _provider(*models: object, **fields: object) -> dict:
    return {"name": "VCRouter", "vendor": "customendpoint", **fields, "models": list(models)}


def _model(model_id: str, **fields: object) -> dict:
    return {"id": model_id, "name": model_id, **fields}


CHAT_ONE, CHAT_TWO = "openrouter@z-chat", "ollama_cloud@a-chat"
FLAGGED = {
    shelf: [f"openai@z-{shelf}", f"openai@a-{shelf}"]
    for shelf in (
        "imageShelf",
        "embeddingsShelf",
        "speechShelf",
        "speechTranscriptionShelf",
        "realtimeTranscriptionShelf",
        "realtimeShelf",
        "liveShelf",
        "decisionShelf",
        "realtimeTranslationShelf",
    )
}
TIERS = [
    {"id": "easy", "name": "簡單", "description": "短問題"},
    {"id": "hard", "name": "困難", "description": "長問題"},
]

# The stored document from before `shelves`, and the models of each feature.
OLD_DOCUMENTS = {
    "no document": (None, {}),
    "empty document": ([], {}),
    "no models": ([{"name": "VCRouter"}], {}),
    "no flags": ([_provider(_model(CHAT_ONE), _model(CHAT_TWO))], {TEXT_SHELF: [CHAT_ONE, CHAT_TWO]}),
    "every flag, in two providers": (
        [
            _provider(
                _model(CHAT_ONE),
                *(_model(ids[0], **{shelf: True}) for shelf, ids in FLAGGED.items()),
            ),
            _provider(
                *(_model(ids[1], **{shelf: True}) for shelf, ids in FLAGGED.items()),
                _model(CHAT_TWO, imageShelf=False),
            ),
        ],
        {TEXT_SHELF: [CHAT_ONE, CHAT_TWO], **FLAGGED},
    ),
    "tiers and a selector": (
        [
            _provider(
                _model(CHAT_ONE, autoTier="hard"),
                _model("openrouter@typesafe/jev", decisionShelf=True),
                _model(CHAT_TWO, autoTier="easy"),
                autoTiers=TIERS,
                selectorShelf=["openrouter@typesafe/jev"],
            )
        ],
        {TEXT_SHELF: [CHAT_ONE, CHAT_TWO], "decisionShelf": ["openrouter@typesafe/jev"]},
    ),
    "damaged parts": (
        [
            None,
            5,
            {"models": 7},
            {"models": None},
            _provider(
                None,
                "x",
                {"id": 3},
                {"name": "no id", "imageShelf": True},
                {"id": "", "speechShelf": True},
                _model(CHAT_ONE, imageShelf="true"),
                _model("openai@two-flags", imageShelf=True, speechShelf=True),
                _model(CHAT_ONE, name="again"),
                _model(CHAT_TWO, autoTier="gone"),
                autoTiers=7,
                selectorShelf="x",
            ),
        ],
        {TEXT_SHELF: [CHAT_ONE, CHAT_TWO], "imageShelf": ["openai@two-flags"], "speechShelf": ["openai@two-flags"]},
    ),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", OLD_DOCUMENTS)
def test_an_old_document_gives_each_feature_the_models_of_its_flags(world, name, kind):
    document, shelves = OLD_DOCUMENTS[name]
    world.check_shelves(kind, document, shelves)


# The field `shelves`: one model can be on several shelves, and each shelf has its own order.

FILES, CAPTIONS = "openai@gpt-transcribe", "openai@gpt-live-transcribe"
SHELVES = {
    TEXT_SHELF: [CHAT_TWO, CHAT_ONE],
    "decisionShelf": [CHAT_ONE],
    "imageShelf": [CHAT_TWO, "openrouter@image"],
    "speechTranscriptionShelf": [FILES, CAPTIONS],
    "realtimeTranscriptionShelf": [CAPTIONS, FILES],
}
NEW_DOCUMENT = [
    _provider(
        # The flags and the order of these entries are wrong on purpose. Only `shelves` counts.
        _model(FILES, speechShelf=True),
        _model(CHAT_ONE, embeddingsShelf=True),
        _model("openrouter@image"),
        _model(CAPTIONS, speechTranscriptionShelf=True),
        _model(CHAT_TWO),
        shelves={**SHELVES, "liveShelf": ["openai@no-entry"]},
    )
]


@pytest.mark.parametrize("kind", KINDS)
def test_a_document_with_shelves_gives_each_feature_its_own_models_and_order(world, kind):
    world.check_shelves(kind, NEW_DOCUMENT, SHELVES)


def _sign_in(world) -> str:
    """The teacher signs in. The result is the address of a new sitting."""
    world.client.post("/auth/google", json={"email": "teacher@school.edu", "name": "Teacher"})
    klass = world.repo.create_class(world.teacher["id"], "Demo", None)
    session = world.repo.create_class_session(klass["id"], world.teacher["id"], "Week 1")
    return f"/teacher/classes/{klass['id']}/sessions/{session['id']}"


def _save(world, target: str, sitting: str, document: object):
    if target == "sitting":
        return world.client.patch(sitting, json={"session_chat_language_models": document})
    return world.client.put("/teacher/router-model-template", json={"router_model_template": document})


def _stored(world, target: str, sitting: str) -> list[dict]:
    if target == "sitting":
        return world.client.get(sitting).json()["session_chat_language_models"]
    return world.client.get("/teacher/router-model-template").json()


TARGETS = pytest.mark.parametrize("target", ["sitting", "template"])


def _saveable(shelves: dict | None = None) -> list[dict]:
    ids = (CHAT_ONE, FILES, CAPTIONS, CHAT_TWO, "openrouter@image")
    return [_provider(*(_model(model_id) for model_id in ids), shelves=SHELVES if shelves is None else shelves)]


@TARGETS
def test_a_save_stores_shelves_and_the_old_flags(world, target):
    sitting = _sign_in(world)
    response = _save(world, target, sitting, _saveable())
    assert response.status_code == 200, response.text
    [stored] = _stored(world, target, sitting)
    assert stored["shelves"] == SHELVES
    assert [
        (model["id"], sorted(key for key in model if key.endswith("Shelf"))) for model in stored["models"]
    ] == [
        (CHAT_TWO, []),
        (CHAT_ONE, []),
        ("openrouter@image", ["imageShelf"]),
        (FILES, ["realtimeTranscriptionShelf", "speechTranscriptionShelf"]),
        (CAPTIONS, ["realtimeTranscriptionShelf", "speechTranscriptionShelf"]),
    ]


@TARGETS
@pytest.mark.parametrize(
    "old_page",
    [
        [_provider(_model(CHAT_ONE))],
        [],
        # The old six-step page, open since before a deploy, sends the stored entries back with several flags on a model.
        [_provider(_model(CHAT_ONE), _model(FILES, speechTranscriptionShelf=True, realtimeTranscriptionShelf=True))],
    ],
)
def test_a_page_that_does_not_know_shelves_cannot_remove_them(world, target, old_page):
    sitting = _sign_in(world)
    assert _save(world, target, sitting, _saveable()).status_code == 200
    before = _stored(world, target, sitting)

    refused = _save(world, target, sitting, old_page)

    assert refused.status_code == 400
    assert "請重新整理頁面" in refused.json()["detail"]
    assert _stored(world, target, sitting) == before
    # A page that knows them can still save.
    assert _save(world, target, sitting, _saveable({TEXT_SHELF: [CHAT_ONE]})).status_code == 200


@TARGETS
def test_wrong_shelves_are_refused_and_a_repeated_id_stays_one_time(world, target):
    sitting = _sign_in(world)
    before = _stored(world, target, sitting)
    for shelves, reason in (
        ({"musicShelf": [CHAT_ONE]}, "不認識的架：musicShelf"),
        ({TEXT_SHELF: ["openai@gone"]}, "沒有對應的模型：openai@gone"),
    ):
        refused = _save(world, target, sitting, _saveable(shelves))
        assert (refused.status_code, reason in refused.json()["detail"]) == (400, True)
    assert _stored(world, target, sitting) == before
    assert _save(world, target, sitting, _saveable({TEXT_SHELF: [CHAT_TWO, CHAT_ONE, CHAT_TWO]})).status_code == 200
    assert _stored(world, target, sitting)[0]["shelves"] == {TEXT_SHELF: [CHAT_TWO, CHAT_ONE]}


def test_an_old_document_that_is_saved_as_it_is_stays_the_same(world):
    sitting = _sign_in(world)
    entries = [
        _model(CHAT_ONE, autoTier="hard"),
        *(_model(ids[0], **{shelf: True}) for shelf, ids in FLAGGED.items()),
        _model(CHAT_TWO, autoTier="easy"),
    ]
    first = _save(world, "sitting", sitting, [_provider(*entries, autoTiers=TIERS)])
    assert first.status_code == 200
    stored = _stored(world, "sitting", sitting)
    assert "shelves" not in stored[0]
    assert [{key: model[key] for key in model if key not in {"url", "requestHeaders"}} for model in stored[0]["models"]] == entries
    assert _save(world, "sitting", sitting, stored).status_code == 200
    assert _stored(world, "sitting", sitting) == stored


def test_an_allowlist_takes_a_model_away_from_chat_only(world):
    sitting = _sign_in(world)
    assert _save(world, "sitting", sitting, _saveable()).status_code == 200
    changed = world.client.patch(sitting, json={"model_allowlist": [CHAT_ONE]})
    assert changed.status_code == 200
    assert changed.json()["model_allowlist"] == [CHAT_ONE]
    [stored] = _stored(world, "sitting", sitting)
    assert stored["shelves"] == {**SHELVES, TEXT_SHELF: [CHAT_ONE]}
    assert {model["id"]: model.get("imageShelf") for model in stored["models"]}[CHAT_TWO] is True


def test_a_new_sitting_gets_the_shelves_of_the_template(world):
    sitting = _sign_in(world)
    assert _save(world, "template", sitting, _saveable()).status_code == 200
    template = _stored(world, "template", sitting)
    created = world.client.post(sitting.rsplit("/", 1)[0], json={
        "name": "Week 2",
        "session_at": "2026-01-01T00:00:00+00:00",
        "expires_at": "2099-01-01T00:00:00+00:00",
    })
    assert created.status_code == 200, created.text
    assert created.json()["session_chat_language_models"] == template


def test_no_list_for_students_or_vs_code_has_shelves(world):
    key = world.key_for("picked", json.dumps(NEW_DOCUMENT))
    headers = {"Authorization": f"Bearer {key}"}
    chat = world.client.get("/extension/chat-language-models", headers=headers)
    assert chat.status_code == 200, chat.text
    [provider] = chat.json()
    assert provider["models"] == [_model(CHAT_TWO), _model(CHAT_ONE)]
    assert "shelves" not in provider
    script = world.client.get("/portal/download/install-vscode-models.ps1", headers=headers)
    assert script.status_code == 200
    assert CHAT_TWO in script.text and "helf" not in script.text and "shelves" not in script.text

    # The list for the teacher comes from the Router Model Template.
    sitting = _sign_in(world)
    assert _save(world, "template", sitting, _saveable()).status_code == 200
    teacher_list = world.client.get("/extension/chat-language-models")
    assert [model["id"] for model in teacher_list.json()[0]["models"]] == [CHAT_TWO, CHAT_ONE]
    assert "helf" not in teacher_list.text and "shelves" not in teacher_list.text


def test_a_student_who_redeems_does_not_get_the_stored_document(world):
    sitting = _sign_in(world)
    assert _save(world, "sitting", sitting, _saveable()).status_code == 200
    code = world.client.get(sitting).json()["invite_code"]
    world.client.post("/auth/google", json={"email": "student@gmail.com", "name": "Student"})
    redeemed = world.client.post("/sessions/redeem", json={"invite_code": code})
    assert redeemed.status_code == 200
    assert "shelves" not in redeemed.text


# `intent=transcription` with a model of 語音對話.


def _speech_document(**shelves: list[str]) -> list[dict]:
    ids = dict.fromkeys(model_id for shelf in shelves.values() for model_id in shelf)
    return [_provider(*(_model(model_id) for model_id in ids), shelves=shelves)]


def test_captions_accept_a_conversation_model_that_is_also_on_the_captions_shelf(tmp_path):
    talks = "openai@gpt-realtime-2.1"
    with VoiceWorld(tmp_path) as voice:
        place = (voice.klass["id"], voice.session["id"])
        voice.repo.update_class_session(*place, classroom_model_choice="picked")
        voice.repo.update_class_session(
            *place,
            session_chat_language_models=_speech_document(realtimeShelf=[talks], realtimeTranscriptionShelf=[CAPTIONS]),
        )
        with voice.open(talks, intent="transcription") as ws:
            error, _ = read_failure(ws)
        assert error["code"] == "voice_conversation_no_captions"
        assert voice.openai.connects == 0

        voice.repo.update_class_session(
            *place,
            session_chat_language_models=_speech_document(
                realtimeShelf=[talks], realtimeTranscriptionShelf=[CAPTIONS, talks]
            ),
        )
        with voice.open(talks, intent="transcription"):
            assert "intent=transcription" in voice.upstream().url
