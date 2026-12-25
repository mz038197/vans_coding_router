"""Upload and download carry the shelves, the Auto Tiers and the selector shelf (ADR-0037, ADR-0121).

The upload of an editor sends the open draft and the file to
``POST /teacher/session-chat-language-models/upload``; the answer becomes the new draft,
which the teacher then saves as usual. Download is the draft as it stands, so it is the
saved document.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.presentation.fastapi.routers import portal_router
from test_auto_tier_save_checks import IMAGE, JEV, LIGHT, STRONG, TWO_TIERS, _document, _Saves, _tier

UPLOAD_URL = "/teacher/session-chat-language-models/upload"
TARGETS = pytest.mark.parametrize("target", ["sitting", "template"])


def _upload(saves, current, uploaded, **choice):
    return saves.client.post(
        UPLOAD_URL, cookies=saves.cookies, json={"current": current, "uploaded": uploaded, **choice}
    )


def _shelves(document):
    return {key: ids for key, ids in _provider(document)["shelves"].items() if ids}


def _model(model_id, **fields):
    return {"id": model_id, "name": f"名稱 {model_id}", **fields}


# One model on two shelves in different orders, tiers, and a selector shelf.
SETTINGS = [
    {
        "autoTiers": TWO_TIERS,
        "selectorShelf": [JEV],
        "shelves": {
            "textShelf": [STRONG, LIGHT],
            "imageShelf": [IMAGE, STRONG],
            "speechTranscriptionShelf": ["openai@stt", "openai@captions"],
            "realtimeTranscriptionShelf": ["openai@captions", "openai@stt"],
        },
        "models": [
            _model(LIGHT, autoTier="t-light", maxInputTokens=1000),
            _model(STRONG, autoTier="t-strong"),
            _model(IMAGE),
            _model("openai@captions"),
            _model("openai@stt"),
        ],
    }
]
CHAT_ONLY = [{"models": [_model("openai@new", maxInputTokens=5), _model(LIGHT, name="新名稱")]}]


def _provider(document):
    assert len(document) == 1
    return document[0]


def _tier_of(document):
    return {model["id"]: model.get("autoTier") for model in _provider(document)["models"]}


@TARGETS
def test_an_uploaded_file_brings_its_tiers_and_model_tiers(tmp_path, target):
    saves = _Saves(tmp_path)
    current = saves.stored(target)

    response = _upload(saves, current, _document(tiers=TWO_TIERS))
    assert response.status_code == 200, response.text
    assert saves.save(target, response.json()).status_code == 200

    stored = saves.stored(target)
    assert _provider(stored)["autoTiers"] == TWO_TIERS
    assert _tier_of(stored) == {LIGHT: "t-light", STRONG: "t-strong"}


@TARGETS
def test_a_file_with_a_selector_shelf_replaces_the_selector_shelf(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, _document(tiers=TWO_TIERS, selector=[JEV])).status_code == 200

    merged = _upload(saves, saves.stored(target), _document(tiers=TWO_TIERS, selector=[])).json()

    assert _provider(merged)["selectorShelf"] == []


@TARGETS
def test_download_then_upload_gives_the_same_settings(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, SETTINGS).status_code == 200
    downloaded = saves.stored(target)

    merged = _upload(saves, _document(models=[_model("openai@other")]), downloaded).json()
    assert saves.save(target, merged).status_code == 200

    assert saves.stored(target) == downloaded
    assert _shelves(downloaded) == SETTINGS[0]["shelves"]
    assert _provider(downloaded)["selectorShelf"] == [JEV]
    assert _tier_of(downloaded) == {
        STRONG: "t-strong", LIGHT: "t-light", IMAGE: None, "openai@stt": None, "openai@captions": None,
    }


def test_a_file_with_old_flags_goes_to_each_feature(tmp_path):
    saves = _Saves(tmp_path)
    models = [
        _model(IMAGE, imageShelf=True), _model(LIGHT), _model("openai@stt", speechTranscriptionShelf=True), _model(STRONG),
    ]

    merged = _upload(saves, SETTINGS, [{"models": models}]).json()

    assert _shelves(merged) == {
        "textShelf": [LIGHT, STRONG], "imageShelf": [IMAGE], "speechTranscriptionShelf": ["openai@stt"],
    }
    # A settings file replaces the tiers and the selector shelf too, also when it has none.
    assert "autoTiers" not in _provider(merged)
    assert "selectorShelf" not in _provider(merged)


def test_a_file_with_only_chat_models_replaces_only_the_text_shelf(tmp_path):
    saves = _Saves(tmp_path)

    merged = _upload(saves, SETTINGS, CHAT_ONLY).json()

    assert _shelves(merged) == {**SETTINGS[0]["shelves"], "textShelf": ["openai@new", LIGHT]}
    assert _provider(merged)["autoTiers"] == TWO_TIERS
    assert _provider(merged)["selectorShelf"] == [JEV]
    names = {model["id"]: model["name"] for model in _provider(merged)["models"]}
    assert names[LIGHT] == "新名稱"
    assert names[STRONG] == f"名稱 {STRONG}"
    assert _tier_of(merged)[STRONG] is None


def test_a_file_with_only_chat_models_keeps_the_flags_of_an_old_draft(tmp_path):
    """The wizard sends a draft with no `shelves`, and reads only the flags of the answer."""
    saves = _Saves(tmp_path)
    draft = [{"selectorShelf": [JEV], "models": [_model(IMAGE, imageShelf=True), _model(STRONG)]}]

    merged = _upload(saves, draft, CHAT_ONLY).json()

    flags = {model["id"]: model.get("imageShelf") for model in _provider(merged)["models"]}
    assert flags == {"openai@new": None, LIGHT: None, IMAGE: True}
    assert _provider(merged)["selectorShelf"] == [JEV]


def test_an_id_in_shelves_with_no_model_is_ignored(tmp_path):
    saves = _Saves(tmp_path)
    file = [{"shelves": {"textShelf": ["openai@gone", LIGHT], "imageShelf": ["openai@gone"]}, "models": [_model(LIGHT)]}]

    assert _shelves(_upload(saves, SETTINGS, file).json()) == {"textShelf": [LIGHT]}


@pytest.mark.parametrize(
    ("file", "reason"),
    [
        ({"dependencies": {}}, "這不是模型設定檔"),
        (["文字"], "這不是模型設定檔"),
        ([{"shelves": None, "models": []}], "架的格式錯誤"),
        ([{"shelves": {"chatShelf": []}, "models": []}], "不認識的架：chatShelf"),
        ([{"shelves": {"textShelf": [["x"]]}, "models": []}], "架的格式錯誤：textShelf"),
        ([{"selectorShelf": JEV, "models": []}], "自動選模架格式錯誤"),
        ([{"models": [{"name": "沒有 id"}]}], "模型缺少 id"),
    ],
)
def test_a_damaged_file_is_refused_with_a_reason(tmp_path, file, reason):
    saves = _Saves(tmp_path)

    response = _upload(saves, SETTINGS, file)

    assert response.status_code == 400
    assert response.json()["detail"] == reason


@pytest.mark.parametrize("choice", ["picked", None])
def test_a_download_with_unfinished_tiers_comes_back_when_nothing_uses_them(tmp_path, choice):
    """As in a save (ADR-0122), only Automatic Models needs finished tiers."""
    saves = _Saves(tmp_path)
    file = [{**SETTINGS[0], "autoTiers": [_tier("t-light", "", ""), _tier("t-strong", "困難")]}]

    accepted = _upload(saves, SETTINGS, file, classroom_model_choice=choice)

    assert accepted.status_code == 200, accepted.text
    assert _provider(accepted.json())["autoTiers"] == file[0]["autoTiers"]
    assert _upload(saves, SETTINGS, file, classroom_model_choice="automatic").status_code == 400


def test_a_model_tier_the_tiers_do_not_name_is_dropped(tmp_path):
    saves = _Saves(tmp_path)
    models = [
        {"id": LIGHT, "name": "light", "autoTier": "t-light"},
        {"id": STRONG, "name": "strong", "autoTier": "t-gone"},
        {"id": "openai@x", "name": "x", "autoTier": ["t-light"]},
    ]

    merged = _upload(saves, saves.stored("sitting"), _document(tiers=TWO_TIERS, models=models))

    assert _tier_of(merged.json()) == {LIGHT: "t-light", STRONG: None, "openai@x": None}


def test_a_file_without_tiers_keeps_the_draft_tiers(tmp_path):
    saves = _Saves(tmp_path)
    current = _document(tiers=TWO_TIERS)
    models = [{"id": LIGHT, "name": "light", "autoTier": "t-strong"}]

    merged = _upload(saves, current, _document(models=models)).json()

    assert _provider(merged)["autoTiers"] == TWO_TIERS
    assert _tier_of(merged) == {LIGHT: "t-strong"}


def test_illegal_uploaded_tiers_are_refused_like_a_save(tmp_path):
    saves = _Saves(tmp_path)
    tiers = [_tier("a", "同名"), _tier("b", "同名")]

    response = _upload(saves, saves.stored("sitting"), _document(tiers=tiers, models=[]))

    assert response.status_code == 400
    assert response.json()["detail"] == "難度名稱「同名」重複"


def test_upload_is_for_teachers(tmp_path):
    saves = _Saves(tmp_path)
    student = saves.repo.upsert_google_user("student@gmail.com", "Student")
    cookies = {"vcr_portal_session": saves.repo.create_router_sign_in(student["id"], "b")[0]}

    response = saves.client.post(
        UPLOAD_URL, cookies=cookies, json={"current": [], "uploaded": _document()}
    )

    assert response.status_code == 403


NODE = shutil.which("node")
DRAFT_JS = Path(portal_router.__file__).parents[1] / "web/model_settings/draft.js"
THROUGH_THE_DRAFT = """
globalThis.window = {};
const { readFileSync } = require("node:fs");
eval(readFileSync(process.argv[1], "utf8"));
const { fromDocument, toDocument } = window.VansModelSettings.draft;
const document = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(toDocument(fromDocument(document, "automatic"))));
"""


def _through_the_draft(document):
    """The document that the settings page downloads or saves after it opens this one."""
    completed = subprocess.run(
        [NODE, "-e", THROUGH_THE_DRAFT, str(DRAFT_JS)],
        input=json.dumps(document), capture_output=True, encoding="utf-8", check=True,
    )
    return json.loads(completed.stdout)


@TARGETS
@pytest.mark.skipif(NODE is None, reason="Node.js is required for browser contract tests")
def test_the_page_downloads_uploads_and_saves_the_same_settings(tmp_path, target):
    saves = _Saves(tmp_path)
    assert saves.save(target, SETTINGS).status_code == 200
    stored = saves.stored(target)
    downloaded = _through_the_draft(stored)
    assert saves.save(target, [{"shelves": {}, "models": []}]).status_code == 200

    draft = _through_the_draft(_upload(saves, _through_the_draft(saves.stored(target)), downloaded).json())

    assert draft == downloaded
    assert saves.save(target, draft).status_code == 200
    assert saves.stored(target) == stored
