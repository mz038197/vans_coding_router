"""The router before and after `shelves` on one database: a deploy and a rollback (ADR 0121).

`old_version()` makes the router read, save and start as commit 142ecf9. Without it, the router is the new one.
"""

from __future__ import annotations

import json
import threading

import pytest

from model_document_world import KINDS, TEXT_SHELF, ModelDocumentWorld
from router_before_shelves.running import old_version
from src.domain.model_shelf import SHELVES, shelf_model_ids
from src.domain.session_model_allowlist import normalize_session_chat_language_models
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories import router_repository_base
from src.infrastructure.repositories.factory import build_router_repository
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository

CHAT_ONE, CHAT_TWO = "openrouter@z-chat", "ollama_cloud@a-chat"
JUDGE, IMAGE = "openrouter@typesafe/jev", "openrouter@image"
FILES, CAPTIONS = "openai@gpt-transcribe", "openai@gpt-live-transcribe"
ONE_FEATURE = {
    "embeddingsShelf": ["openai@z-embed", "openai@a-embed"],
    "speechShelf": ["openai@tts"],
    "liveShelf": ["openai@live"],
    "realtimeShelf": ["openai@gpt-realtime-2.1"],
    "realtimeTranslationShelf": ["openai@translate"],
}
TIERS = [
    {"id": "easy", "name": "簡單", "description": "短問題"},
    {"id": "hard", "name": "困難", "description": "長問題"},
]


def _saved_by_the_new_version(
    shelves: dict[str, list[str]], tiers: dict[str, str] | None = None, **fields: object
) -> list[dict]:
    ids = dict.fromkeys(model_id for on_shelf in shelves.values() for model_id in on_shelf)
    models = [
        {"id": model_id, "name": model_id, **({"autoTier": tiers[model_id]} if model_id in (tiers or {}) else {})}
        for model_id in ids
    ]
    return normalize_session_chat_language_models([{"name": "VCRouter", **fields, "shelves": shelves, "models": models}])


# Two chat models are also on another shelf, and two speech models have two flags.
SEVERAL_FLAGS = _saved_by_the_new_version(
    {
        "imageShelf": [CHAT_TWO, IMAGE],
        "decisionShelf": [CHAT_ONE, JUDGE],
        "speechTranscriptionShelf": [FILES, CAPTIONS],
        "realtimeTranscriptionShelf": [CAPTIONS, FILES],
        **ONE_FEATURE,
        TEXT_SHELF: [CHAT_TWO, CHAT_ONE],
    }
)
# No model has more than one flag, so the old version can save it.
ONE_FLAG_SHELVES = {
    "imageShelf": [CHAT_TWO, IMAGE],
    "decisionShelf": [CHAT_ONE, JUDGE],
    "speechTranscriptionShelf": [FILES],
    "realtimeTranscriptionShelf": [CAPTIONS],
    **ONE_FEATURE,
    TEXT_SHELF: [CHAT_TWO, CHAT_ONE],
}
ONE_FLAG = _saved_by_the_new_version(ONE_FLAG_SHELVES)
ONE_FLAG_AS_FLAGS = {**ONE_FLAG_SHELVES, "imageShelf": [IMAGE], "decisionShelf": [JUDGE]}


@pytest.fixture
def world(tmp_path):
    return ModelDocumentWorld(tmp_path)


@pytest.mark.parametrize("kind", KINDS)
def test_the_old_version_reads_a_new_document(world, kind):
    with old_version():
        world.check_shelves(
            kind,
            SEVERAL_FLAGS,
            {
                TEXT_SHELF: [CHAT_TWO, CHAT_ONE],
                "imageShelf": [IMAGE],
                "decisionShelf": [JUDGE],
                # The old version has one order for all shelves.
                "speechTranscriptionShelf": [FILES, CAPTIONS],
                "realtimeTranscriptionShelf": [FILES, CAPTIONS],
                **ONE_FEATURE,
            },
        )


def test_the_old_version_leaves_shelves_in_two_chat_lists(world):
    key = world.key_for("picked", json.dumps(SEVERAL_FLAGS))
    world.repo.save_router_model_template(world.teacher["id"], SEVERAL_FLAGS)
    address = "/extension/chat-language-models"

    def lists():
        # First the list of a student, then the list of the teacher from the template.
        student = world.client.get(address, headers={"Authorization": f"Bearer {key}"})
        world.client.post("/auth/google", json={"email": "teacher@school.edu", "name": "Teacher"})
        return [student.json(), world.client.get(address).json()]

    with old_version():
        old = lists()
    for [old_provider], [new_provider] in zip(old, lists(), strict=True):
        assert old_provider.pop("shelves") == SEVERAL_FLAGS[0]["shelves"]
        assert old_provider == new_provider
        assert [model["id"] for model in new_provider["models"]] == [CHAT_TWO, CHAT_ONE]


class Editor:
    """The teacher at the Portal, with one sitting and the Router Model Template."""

    def __init__(self, world: ModelDocumentWorld, target: str, document: list[dict]):
        self.client, self.target = world.client, target
        self.client.post("/auth/google", json={"email": "teacher@school.edu", "name": "Teacher"})
        klass = world.repo.create_class(world.teacher["id"], "Demo", None)
        session = world.repo.create_class_session(klass["id"], world.teacher["id"], "Week 1")
        self.sitting = f"/teacher/classes/{klass['id']}/sessions/{session['id']}"
        world.repo.update_class_session(klass["id"], session["id"], session_chat_language_models=document)
        world.repo.save_router_model_template(world.teacher["id"], document)

    def stored(self) -> list[dict]:
        if self.target == "sitting":
            return self.client.get(self.sitting).json()["session_chat_language_models"]
        return self.client.get("/teacher/router-model-template").json()

    def save(self, document: list[dict]):
        if self.target == "sitting":
            return self.client.patch(self.sitting, json={"session_chat_language_models": document})
        return self.client.put("/teacher/router-model-template", json={"router_model_template": document})


TARGETS = pytest.mark.parametrize("target", ["sitting", "template"])


def _check_the_new_version_reads(tmp_path, target: str, document: list[dict], shelves: dict[str, list[str]]) -> None:
    """What a student key (sitting) or a Personal API Key (template) can list and call."""
    folder = tmp_path / "reader"
    folder.mkdir()
    kind = "picked" if target == "sitting" else "personal"
    ModelDocumentWorld(folder).check_shelves(kind, document, shelves)


@TARGETS
def test_after_a_save_of_the_old_version_the_flags_decide(world, tmp_path, target):
    editor = Editor(world, target, ONE_FLAG)
    with old_version():
        saved = editor.save(editor.stored())
    assert saved.status_code == 200, saved.text

    stored = editor.stored()
    assert "shelves" not in stored[0]
    _check_the_new_version_reads(tmp_path, target, stored, ONE_FLAG_AS_FLAGS)
    # The teacher adds the lost shelves again.
    assert editor.save(ONE_FLAG).status_code == 200
    assert editor.stored() == ONE_FLAG


@TARGETS
def test_the_old_version_refuses_a_model_with_two_flags(world, target):
    editor = Editor(world, target, SEVERAL_FLAGS)
    with old_version():
        refused = editor.save(editor.stored())
        assert (refused.status_code, refused.json()["detail"]) == (400, "一個 Model ID 只能屬於一個架")
        assert editor.stored() == SEVERAL_FLAGS

        # The teacher removes the two models, and then adds one of them to one shelf.
        [provider] = editor.stored()
        others = [model for model in provider["models"] if model["id"] not in {FILES, CAPTIONS}]
        assert editor.save([{**provider, "models": others}]).status_code == 200
        [provider] = editor.stored()
        captions = {"id": CAPTIONS, "name": CAPTIONS, "realtimeTranscriptionShelf": True}
        assert editor.save([{**provider, "models": [*provider["models"], captions]}]).status_code == 200
    stored = editor.stored()
    assert shelf_model_ids(stored, "speechTranscriptionShelf") == []
    assert shelf_model_ids(stored, "realtimeTranscriptionShelf") == [CAPTIONS]


@TARGETS
def test_the_old_version_refuses_a_selector_and_a_chat_model_with_no_tier(world, target):
    document = _saved_by_the_new_version(
        {TEXT_SHELF: [CHAT_TWO, CHAT_ONE]}, {CHAT_TWO: "easy"}, autoTiers=TIERS, selectorShelf=[JUDGE]
    )
    editor = Editor(world, target, document)
    with old_version():
        refused = editor.save(editor.stored())
        assert refused.status_code == 400
        assert refused.json()["detail"] == f"自動選模架有 Model ID 時，每個對話模型都要有難度：{CHAT_ONE}"
        assert editor.stored() == document
    assert editor.stored() == document


def test_a_model_that_the_old_allowlist_removes_leaves_all_its_shelves(world, tmp_path):
    editor = Editor(world, "sitting", SEVERAL_FLAGS)
    with old_version():
        changed = world.client.patch(editor.sitting, json={"model_allowlist": [CHAT_ONE]})
    assert changed.status_code == 200, changed.text
    assert changed.json()["model_allowlist"] == [CHAT_ONE]

    stored = editor.stored()
    assert stored[0]["shelves"] == SEVERAL_FLAGS[0]["shelves"]
    _check_the_new_version_reads(
        tmp_path,
        "sitting",
        stored,
        {**SEVERAL_FLAGS[0]["shelves"], TEXT_SHELF: [CHAT_ONE], "imageShelf": [IMAGE]},
    )


# The start step that moves `openai@gpt-live-transcribe` (ADR 0119), on each database.


@pytest.fixture(params=["sqlite", "postgres"])
def start_router(request, tmp_path):
    """Start a router on the same database. Each call is one start."""
    auth = AuthSettings(teacher_domain="school.edu", session_secret="test-secret")
    if request.param == "sqlite":
        path = str(tmp_path / "router.db")
        settings = RouterSettings(auth=auth, database=DatabaseSettings(path=path, archive_dir=str(tmp_path / "archive")))
        yield lambda: SqliteRouterRepository(path, settings)
        return
    url = request.getfixturevalue("postgres_url")
    settings = RouterSettings(auth=auth, database=DatabaseSettings(url=url, archive_dir=str(tmp_path / "archive")))
    started = []

    def start():
        started.append(build_router_repository(settings))
        return started[-1]

    yield start
    with start()._connect() as conn:
        conn.execute("TRUNCATE class_sessions, classes, user_roles, users RESTART IDENTITY CASCADE")
    for repo in started:
        repo.close()


class Stored:
    """One sitting and one template in the database, with no model at first."""

    def __init__(self, repo):
        self.repo = repo
        self.teacher_id = repo.upsert_google_user("teacher@school.edu", "Teacher")["id"]
        repo.update_user(self.teacher_id, roles=["teacher"])
        self.class_id = repo.create_class(self.teacher_id, "Demo", None)["id"]
        self.session_id = repo.create_class_session(self.class_id, self.teacher_id, "Week 1")["id"]
        self.save("sitting", [])
        self.save("template", [])

    def save(self, target: str, document: list[dict]) -> None:
        if target == "sitting":
            self.repo.update_class_session(self.class_id, self.session_id, session_chat_language_models=document)
        else:
            self.repo.save_router_model_template(self.teacher_id, document)

    def read(self, target: str) -> list[dict]:
        if target == "sitting":
            return self.repo.get_session_chat_language_models(self.session_id)
        return self.repo.get_router_model_template(self.teacher_id)


@TARGETS
@pytest.mark.parametrize(
    "captions_shelves",
    [("speechTranscriptionShelf",), ("speechTranscriptionShelf", "realtimeTranscriptionShelf")],
    ids=["one shelf", "both speech shelves"],
)
def test_a_start_of_the_old_version_does_not_change_what_the_new_version_reads(start_router, target, captions_shelves):
    shelves = {TEXT_SHELF: [CHAT_ONE], **{shelf: [CAPTIONS] for shelf in captions_shelves}}
    document = _saved_by_the_new_version(shelves)
    stored = Stored(start_router())
    stored.save(target, document)

    with old_version():
        start_router()

    after = stored.read(target)
    # The old step moved the flag, so this test compares two different texts.
    assert after != document
    assert after[0]["models"][1]["realtimeTranscriptionShelf"] is True
    assert "speechTranscriptionShelf" not in after[0]["models"][1]
    assert {shelf: ids for shelf in SHELVES if (ids := shelf_model_ids(after, shelf))} == shelves
    start_router()
    assert stored.read(target) == after


OLD_FORM = [{"name": "VCRouter", "models": [{"id": CAPTIONS, "name": "字幕", "speechTranscriptionShelf": True}]}]
NEWER = {
    "old version": [{**OLD_FORM[0], "models": [*OLD_FORM[0]["models"], {"id": CHAT_ONE, "name": "新加的"}]}],
    "new version": _saved_by_the_new_version({TEXT_SHELF: [CHAT_ONE], "speechTranscriptionShelf": [CAPTIONS]}),
}


@TARGETS
@pytest.mark.parametrize("saved_by", NEWER)
@pytest.mark.parametrize("whole_start", [False, True], ids=["step", "whole start"])
def test_a_start_keeps_a_document_that_another_version_saves_at_the_same_time(
    start_router, monkeypatch, target, saved_by, whole_start
):
    repo = start_router()
    stored = Stored(repo)
    stored.save(target, OLD_FORM)
    move = router_repository_base._with_live_transcribe_moved
    saves: list[threading.Thread] = []
    saved_before_the_write: list[bool] = []

    def save_between_the_read_and_the_write(text):
        save = threading.Thread(target=stored.save, args=(target, NEWER[saved_by]))
        saves.append(save)
        save.start()
        # A whole start can hold a lock. The save then waits, and it comes after the start.
        save.join(timeout=1)
        saved_before_the_write.append(not save.is_alive())
        return move(text)

    monkeypatch.setattr(router_repository_base, "_with_live_transcribe_moved", save_between_the_read_and_the_write)
    if whole_start:
        start_router()
    else:
        with repo._connect() as conn:
            repo._move_live_transcribe_to_captions_shelf(conn)
    [save] = saves
    save.join(timeout=30)

    assert not save.is_alive()
    if not whole_start:
        assert saved_before_the_write == [True]
    assert stored.read(target) == NEWER[saved_by]
