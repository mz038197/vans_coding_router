"""Model documents for the tests of the startup migration of ADR 0119 (SQLite and Postgres)."""

import json
from typing import Any

CAPTIONS = "openai@gpt-live-transcribe"


def _document(*shelf_of_captions: str) -> list[dict[str, Any]]:
    return [
        {
            "name": "VCRouter",
            "vendor": "customendpoint",
            "autoTiers": [{"name": "簡單", "description": "短問題"}],
            "models": [
                {"id": "openrouter@openai/gpt-4o-transcribe", "name": "OR", "speechTranscriptionShelf": True},
                {
                    "id": CAPTIONS,
                    "name": "字幕模型",
                    "url": "https://ai.vanscoding.com/v1",
                    "maxInputTokens": 262144,
                    **{key: True for key in shelf_of_captions},
                },
                {"id": "openai@gpt-transcribe", "name": "檔案", "speechTranscriptionShelf": True, "extra": {"a": [1.5]}},
                {"id": "openrouter@gpt-live-transcribe", "name": "OR 2", "speechTranscriptionShelf": True},
                {"id": "openai@gpt-realtime-2.1", "name": "對話", "realtimeShelf": True},
                {"id": "ollama@gemma4", "name": "文字"},
            ],
        },
        {"name": "Other", "models": [{"id": "x@y", "name": "Y"}]},
    ]


OLD_DOCUMENT = _document("speechTranscriptionShelf")
MOVED_DOCUMENT = _document("realtimeTranscriptionShelf")

# The same model on another shelf, on the text shelf, or with a flag that is not true.
NOTHING_TO_MOVE = [
    MOVED_DOCUMENT,
    _document("realtimeShelf"),
    _document("liveShelf"),
    _document(),
    [{"models": [{"id": CAPTIONS, "speechTranscriptionShelf": False}]}],
    [{"models": [{"id": "openai@gpt-transcribe", "speechTranscriptionShelf": True}]}],
]

# The teacher put the captions model on both speech shelves with `shelves` (ADR 0121). A start leaves it there.
SHELVES_DOCUMENT = [
    {
        "name": "VCRouter",
        "vendor": "customendpoint",
        "shelves": {
            "textShelf": ["ollama@two", "ollama@one"],
            "imageShelf": ["ollama@one"],
            "speechTranscriptionShelf": [CAPTIONS],
            "realtimeTranscriptionShelf": ["openai@gpt-transcribe", CAPTIONS],
        },
        "models": [
            {"id": "ollama@two", "name": "二"},
            {"id": "ollama@one", "name": "一"},
            {"id": CAPTIONS, "name": "字幕", "speechTranscriptionShelf": True, "realtimeTranscriptionShelf": True},
            {"id": "openai@gpt-transcribe", "name": "檔案", "realtimeTranscriptionShelf": True},
        ],
    }
]


def check_repository_reads_shelves(repo, session_id: int, teacher_id: int) -> None:
    """What a repository answers for a sitting and a template with SHELVES_DOCUMENT."""
    [provider] = SHELVES_DOCUMENT
    for shelf, ids in provider["shelves"].items():
        assert repo.get_shelf_model_ids(session_id, shelf) == ids
    assert repo.get_shelf_model_ids(session_id, "liveShelf") == []
    assert repo.get_session_model_allowlist(session_id) == ["ollama@two", "ollama@one"]
    assert repo.get_session_chat_language_models(session_id) == SHELVES_DOCUMENT
    assert repo.get_router_model_template(teacher_id) == SHELVES_DOCUMENT


def check_allowlist_change_keeps_the_other_shelves(repo, session_id: int) -> None:
    class_id = repo.get_class_session(session_id)["class_id"]
    changed = repo.update_class_session(class_id, session_id, model_allowlist=["ollama@two"])
    assert changed["model_allowlist"] == ["ollama@two"]
    assert repo.get_shelf_model_ids(session_id, "imageShelf") == ["ollama@one"]
    assert repo.get_shelf_model_ids(session_id, "speechTranscriptionShelf") == [CAPTIONS]
    assert repo.get_shelf_model_ids(session_id, "realtimeTranscriptionShelf") == ["openai@gpt-transcribe", CAPTIONS]


_ENTRY = json.dumps({"id": CAPTIONS, "speechTranscriptionShelf": True})

# Stored text that is empty or damaged. The start must leave each one as it is.
DAMAGED_TEXTS = [
    "",
    "   ",
    "null",
    "[]",
    "5",
    json.dumps(CAPTIONS),
    f'[{{"models": [{_ENTRY}',
    f"{{'id': '{CAPTIONS}'}}",
    f'{{"models": [{_ENTRY}]}}',
    f"[{_ENTRY}]",
    f"[[{_ENTRY}]]",
    f'[null, 5, "{CAPTIONS}"]',
    f'[{{"name": "{CAPTIONS}"}}]',
    f'[{{"models": null, "name": "{CAPTIONS}"}}]',
    f'[{{"models": "{CAPTIONS}"}}]',
    f'[{{"models": 7, "name": "{CAPTIONS}"}}]',
    f'[{{"models": {_ENTRY}}}]',
    f'[{{"models": [null, 5, "{CAPTIONS}", [{_ENTRY}]]}}]',
    f'[{{"models": [{{"id": ["{CAPTIONS}"], "speechTranscriptionShelf": true}}]}}]',
    f'[{{"models": [{{"id": "{CAPTIONS}", "speechTranscriptionShelf": "true"}}]}}]',
    # Too deep for the JSON parser.
    f'["{CAPTIONS}", ' + "[" * 200_000 + "]" * 200_000 + "]",
    # Half of an emoji: the parser reads it, but no database can store the text again.
    f'[{{"name": "\\ud83d", "models": [{_ENTRY}]}}]',
]

# A damaged part next to a good entry: the router reads the good entry, so it moves.
PARTLY_DAMAGED_TEXT = f'[null, {{"models": 7}}, {{"models": [null, 5, {_ENTRY}, {{"id": 3}}]}}]'
PARTLY_DAMAGED_MOVED = [
    None,
    {"models": 7},
    {"models": [None, 5, {"id": CAPTIONS, "realtimeTranscriptionShelf": True}, {"id": 3}]},
]
