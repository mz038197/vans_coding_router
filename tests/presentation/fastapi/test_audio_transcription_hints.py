"""File Transcription word and language hints reach OpenAI and OpenRouter (ADR 0117).

Each test calls the router over HTTP. Only the upstream HTTP is faked, and the assertions
read the multipart body that the router really sent.
"""

from __future__ import annotations

from email.parser import BytesParser
from email.policy import HTTP

import httpx
import pytest
from fastapi.testclient import TestClient

from presentation.fastapi.test_vcr_auto_walk import _document, _Harness, _model, _provider
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID

OPENAI = "openai@gpt-transcribe"
OPENROUTER = "openrouter@vendor/scribe"
UNUSED_HEADER = "X-VCR-Unused-Parameters"
CREDIT = (
    '{"error":{"message":"Insufficient credits. Add more using '
    'https://openrouter.ai/credits","metadata":{"error_type":"payment_required"}}}'
)


class _Upstream:
    """The fake HTTP side of one provider. It keeps each request that the router sent."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body = '{"text":"hello"}'

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, text=self.body)

    def parts(self) -> list[tuple[str, str]]:
        """(name, value) of each form field of the only request, in the order sent."""
        [request] = self.requests
        head = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
        message = BytesParser(policy=HTTP).parsebytes(head + request.content)
        return [
            (
                part.get_param("name", header="content-disposition"),
                part.get_payload(decode=True).decode("utf-8"),
            )
            for part in message.iter_parts()
        ]

    def values(self, name: str) -> list[str]:
        return [value for key, value in self.parts() if key == name]


class _Classroom:
    def __init__(self, tmp_path) -> None:
        self._harness = _Harness(tmp_path)
        self.openai = self._fake("openai")
        self.openrouter = self._fake("openrouter")
        teacher_id = self._harness.teacher["id"]
        self._headers = {
            "Authorization": f"Bearer {self._harness.repo.issue_long_lived_key(teacher_id)}"
        }
        self.shelf(OPENAI, OPENROUTER)
        self._client = TestClient(self._harness.app)

    def _fake(self, name: str) -> _Upstream:
        upstream = _Upstream()
        gateway = _provider(name)
        gateway._client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self._harness.gateway.gateways[name] = gateway
        return upstream

    def shelf(self, *model_ids: str) -> None:
        self._harness.repo.save_router_model_template(
            self._harness.teacher["id"],
            _document([_model(model_id, speechTranscriptionShelf=True) for model_id in model_ids]),
        )

    def transcribe(self, model: str, **fields: str | list[str]) -> httpx.Response:
        return self._client.post(
            "/v1/audio/transcriptions",
            headers=self._headers,
            data={"model": model, **fields},
            files={"file": ("clip.wav", b"RIFFaudio", "audio/wav")},
        )


@pytest.fixture
def classroom(tmp_path) -> _Classroom:
    return _Classroom(tmp_path)


def test_openai_gets_every_value_with_the_names_as_sent(classroom: _Classroom):
    response = classroom.transcribe(
        OPENAI, **{"keywords[]": ["海盜店長", "點心店", "金幣"], "languages": ["zh-tw", "en"]}
    )

    assert response.status_code == 200
    assert classroom.openai.values("keywords[]") == ["海盜店長", "點心店", "金幣"]
    assert classroom.openai.values("languages") == ["zh-tw", "en"]
    assert UNUSED_HEADER not in response.headers


@pytest.mark.parametrize("provider", ["openai", "openrouter"])
def test_a_basic_request_reaches_the_provider_unchanged(classroom: _Classroom, provider: str):
    model = {"openai": OPENAI, "openrouter": OPENROUTER}[provider]

    response = classroom.transcribe(
        model, language="zh", prompt="菜單", response_format="json", temperature="0"
    )

    assert response.status_code == 200
    assert response.json() == {"text": "hello"}
    assert UNUSED_HEADER not in response.headers
    assert getattr(classroom, provider).parts() == [
        ("model", model.partition("@")[2]),
        ("language", "zh"),
        ("prompt", "菜單"),
        ("response_format", "json"),
        ("temperature", "0"),
        ("file", "RIFFaudio"),
    ]


def test_a_repeated_model_sends_only_the_model_that_was_checked(classroom: _Classroom):
    response = classroom.transcribe(["openai@not-on-the-shelf", OPENAI])

    assert response.status_code == 200
    assert classroom.openai.values("model") == ["gpt-transcribe"]


@pytest.mark.parametrize("name", ["keywords", "keywords[]"])
def test_openrouter_gets_one_keyterms_field_for_each_word(classroom: _Classroom, name: str):
    response = classroom.transcribe(OPENROUTER, **{name: ["海盜店長", "點心店", "金幣"]})

    assert response.status_code == 200
    assert classroom.openrouter.parts() == [
        ("model", "vendor/scribe"),
        ("keyterms[]", "海盜店長"),
        ("keyterms[]", "點心店"),
        ("keyterms[]", "金幣"),
        ("file", "RIFFaudio"),
    ]
    assert UNUSED_HEADER not in response.headers


@pytest.mark.parametrize("name", ["languages", "languages[]"])
@pytest.mark.parametrize(("sent", "received"), [("en", "en"), ("zh-tw", "zh")])
def test_openrouter_gets_one_language_without_its_region(
    classroom: _Classroom, name: str, sent: str, received: str
):
    response = classroom.transcribe(OPENROUTER, **{name: sent})

    assert response.status_code == 200
    assert classroom.openrouter.parts() == [
        ("model", "vendor/scribe"),
        ("language", received),
        ("file", "RIFFaudio"),
    ]
    assert UNUSED_HEADER not in response.headers


def test_openrouter_language_loses_its_region_too(classroom: _Classroom):
    classroom.transcribe(OPENROUTER, language="zh-TW")

    assert classroom.openrouter.values("language") == ["zh"]


def test_openrouter_gets_only_the_last_value_of_a_repeated_language(classroom: _Classroom):
    response = classroom.transcribe(OPENROUTER, language=["en", "zh-tw"])

    assert response.status_code == 200
    assert classroom.openrouter.parts() == [
        ("model", "vendor/scribe"),
        ("language", "zh"),
        ("file", "RIFFaudio"),
    ]
    assert UNUSED_HEADER not in response.headers


def test_openai_gets_every_value_of_a_repeated_language(classroom: _Classroom):
    response = classroom.transcribe(OPENAI, language=["zh-tw", "en"])

    assert response.status_code == 200
    assert classroom.openai.values("language") == ["zh-tw", "en"]


@pytest.mark.parametrize("name", ["languages", "languages[]"])
def test_openrouter_gets_no_language_when_the_request_has_several(classroom: _Classroom, name: str):
    response = classroom.transcribe(OPENROUTER, **{name: ["zh", "en"]})

    assert response.status_code == 200
    assert response.json() == {"text": "hello"}
    assert response.headers[UNUSED_HEADER] == "languages"
    assert classroom.openrouter.parts() == [("model", "vendor/scribe"), ("file", "RIFFaudio")]


def _assert_language_conflict(response: httpx.Response) -> None:
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"] == "languages"
    assert error["message"] == "language 和 languages 只能擇一使用"


@pytest.mark.parametrize("stream", [{}, {"stream": "true"}])
def test_openrouter_refuses_language_together_with_languages(classroom: _Classroom, stream: dict):
    response = classroom.transcribe(OPENROUTER, language="zh", languages="en", **stream)

    _assert_language_conflict(response)
    assert classroom.openrouter.requests == []


def test_openai_gets_language_together_with_languages(classroom: _Classroom):
    response = classroom.transcribe(OPENAI, language="zh", languages="en")

    assert response.status_code == 200
    assert classroom.openai.values("language") == ["zh"]
    assert classroom.openai.values("languages") == ["en"]


def test_vcr_auto_refuses_both_language_fields_when_any_model_is_on_openrouter(classroom: _Classroom):
    response = classroom.transcribe(VCR_AUTO_MODEL_ID, language="zh", languages="en")

    _assert_language_conflict(response)
    assert classroom.openai.requests == []
    assert classroom.openrouter.requests == []


def test_vcr_auto_forwards_both_language_fields_when_every_model_is_on_openai(classroom: _Classroom):
    classroom.shelf(OPENAI)

    response = classroom.transcribe(VCR_AUTO_MODEL_ID, language="zh", languages="en")

    assert response.status_code == 200
    assert classroom.openai.values("languages") == ["en"]


def test_vcr_auto_keeps_an_openrouter_model_for_several_languages(classroom: _Classroom):
    classroom.shelf(OPENROUTER, OPENAI)

    response = classroom.transcribe(VCR_AUTO_MODEL_ID, languages=["zh", "en"])

    assert response.status_code == 200
    assert response.headers[UNUSED_HEADER] == "languages"
    assert len(classroom.openrouter.requests) == 1
    assert classroom.openai.requests == []


def test_vcr_auto_header_is_about_the_model_that_answered(classroom: _Classroom):
    classroom.shelf(OPENROUTER, OPENAI)
    classroom.openrouter.status = 402
    classroom.openrouter.body = CREDIT

    response = classroom.transcribe(VCR_AUTO_MODEL_ID, languages=["zh", "en"])

    assert response.status_code == 200
    assert UNUSED_HEADER not in response.headers
    assert len(classroom.openrouter.requests) == 1
    assert classroom.openai.values("languages") == ["zh", "en"]
