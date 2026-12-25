"""What a key can list and call with one stored model document, for each of the ten features."""

from __future__ import annotations

import json

from realtime_model_lists import ModelListWorld
from src.domain.errors import AppError
from src.presentation.fastapi.routers.live_router import create_live_router

TEXT_SHELF = "textShelf"
# The feature, its list, and the reason when its shelf is empty.
FEATURES = {
    TEXT_SHELF: ("/v1/models", "model_not_allowed"),
    "imageShelf": ("/v1/images/models", "image_generation_disabled"),
    "embeddingsShelf": ("/v1/embeddings/models", "embeddings_disabled"),
    "speechShelf": ("/v1/audio/speech/models", "tts_disabled"),
    "speechTranscriptionShelf": ("/v1/audio/transcriptions/models", "speech_transcription_disabled"),
    "realtimeTranscriptionShelf": ("/v1/realtime/transcription/models", "realtime_transcription_disabled"),
    "realtimeShelf": ("/v1/realtime/models", "voice_conversation_disabled"),
    "liveShelf": ("/v1/live/models", "live_disabled"),
    "decisionShelf": ("/v1/decisions/models", "decision_disabled"),
    "realtimeTranslationShelf": ("/v1/realtime/translations/models", "realtime_translation_disabled"),
}
# These two lists refuse a classroom key when the shelf is empty.
LISTS_THAT_REFUSE = {"imageShelf", "embeddingsShelf"}
KINDS = ("automatic", "picked", "undecided", "personal")


class ModelDocumentWorld(ModelListWorld):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        # The list of Live models does not use the calls, so this world has none.
        self.client.app.include_router(create_live_router(None, self.api))

    def key_for(self, kind: str, text: str | None) -> str:
        """A key of this kind. `text` goes into the database as it is; None is no document."""
        if kind == "personal":
            key = self.personal_key([])
            self._store("router_model_templates", "document_json", text or "")
            return key
        key = self.classroom_key(None if kind == "undecided" else kind, [])
        self._store("class_sessions", "session_chat_language_models_json", text)
        return key

    def _store(self, table: str, column: str, text: str | None) -> None:
        with self.repo._connect() as conn:
            conn.execute(f"UPDATE {table} SET {column} = ?", (text,))

    def stored_text(self, kind: str) -> str | None:
        table, column = (
            ("router_model_templates", "document_json")
            if kind == "personal"
            else ("class_sessions", "session_chat_language_models_json")
        )
        with self.repo._connect() as conn:
            [row] = conn.execute(f"SELECT {column} AS text FROM {table}").fetchall()
        return row["text"]

    def listing(self, shelf: str, key: str) -> list[str] | str:
        """The Model IDs of the list, or the code of the refusal."""
        response = self.get(FEATURES[shelf][0], key)
        if response.status_code != 200:
            return response.json()["error"]["code"]
        return [item["id"] for item in response.json()["data"]]

    def call(self, shelf: str, key: str, model: str) -> str | None:
        """The model that gets the call, or the code of the refusal."""
        auth = self.repo.verify_api_key_context(key)
        checks = {
            "realtimeTranscriptionShelf": self.api._assert_realtime_transcription_allowed,
            "realtimeShelf": self.api.assert_realtime_allowed,
            "liveShelf": self.api.assert_live_allowed,
            "realtimeTranslationShelf": self.api.assert_realtime_translation_allowed,
        }
        if shelf in checks:
            # These features need a socket or a browser call. The check of the shelf is the same.
            try:
                checks[shelf](auth, model)
            except AppError as refusal:
                return refusal.code
            ids = self.api._shelf_model_ids(auth, shelf)
            return ids[0] if model == "vcr-auto" else model
        gateway = self.api.gateway
        address, body, sent = {
            TEXT_SHELF: (
                "/v1/chat/completions",
                {"messages": [{"role": "user", "content": "hi"}]},
                lambda: gateway.last_nonstream_req.model,
            ),
            "imageShelf": ("/v1/images", {"prompt": "cat"}, lambda: gateway.last_images_body["model"]),
            "embeddingsShelf": ("/v1/embeddings", {"input": "hi"}, lambda: gateway.last_embeddings_body["model"]),
            "speechShelf": (
                "/v1/audio/speech",
                {"input": "hi", "voice": "alloy"},
                lambda: gateway.last_audio_speech_body["model"],
            ),
            "speechTranscriptionShelf": (
                "/v1/audio/transcriptions",
                None,
                lambda: gateway.last_audio_transcriptions_fields["model"],
            ),
            "decisionShelf": (
                "/v1/decisions",
                {"state": "s", "questions": {}},
                lambda: gateway.last_decision_body["model"],
            ),
        }[shelf]
        headers = {"Authorization": f"Bearer {key}"}
        if body is None:
            files = {"file": ("clip.wav", b"RIFFaudio", "audio/wav")}
            response = self.client.post(address, headers=headers, data={"model": model}, files=files)
        else:
            response = self.client.post(address, headers=headers, json={**body, "model": model})
        if response.status_code != 200:
            return response.json()["error"]["code"]
        return sent()

    def check_shelves(self, kind: str, document: object, shelves: dict[str, list[str]]) -> None:
        """Each feature lists and accepts exactly `shelves`, by the rules of the kind of key.

        `document` is the stored text, or a value to store as JSON.
        """
        text = document if document is None or isinstance(document, str) else json.dumps(document)
        key = self.key_for(kind, text)
        every_id = {model_id for ids in shelves.values() for model_id in ids} | {"openai@not-in-the-document"}
        for shelf, (_, disabled) in FEATURES.items():
            ids = shelves.get(shelf, [])
            if kind == "personal":
                listed = ["vcr-auto", *ids] if ids else []
            elif not ids and shelf in LISTS_THAT_REFUSE:
                listed = disabled
            else:
                listed = ids if kind == "picked" else ["vcr-auto"]
            assert self.listing(shelf, key) == listed, (kind, shelf)

            for model in ("vcr-auto", *sorted(every_id)):
                named, auto = model in ids, model == "vcr-auto"
                if not ids:
                    result = disabled
                elif auto and kind != "picked":
                    result = ids[0]
                elif named and kind != "automatic":
                    result = model
                else:
                    result = "model_not_allowed"
                assert self.call(shelf, key, model) == result, (kind, shelf, model)
        assert self.stored_text(kind) == (text if kind != "personal" else text or "")
