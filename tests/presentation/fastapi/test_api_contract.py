from src.domain.errors import UpstreamServiceError

from api_test_utils import build_test_client
from fakes import FakeApiKeyRepository


def _assert_malformed_body_refusal(response, *, param, message=None):
    """ADR-0098：OpenAI 相容路徑上的格式錯誤是 400，OpenAI 錯誤格式，不回顯輸入。"""
    assert response.status_code == 400
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "invalid_request_body"
    assert error["param"] == param
    if message is not None:
        assert error["message"] == message
    assert "Value error, " not in error["message"]
    assert "input" not in error
    assert "detail" not in payload


class _RefusesEveryUse:
    """A dependency that is down: any use of it fails."""

    def __getattr__(self, name):
        raise AssertionError(f"/health used {name}")


def test_health_answers_only_that_the_router_is_alive(fake_logger):
    client = build_test_client(_RefusesEveryUse(), _RefusesEveryUse(), fake_logger)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_models_endpoint_contract(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.get("/v1/models", headers={"Authorization": "Bearer valid-key"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "list"
    assert isinstance(payload["data"], list)
    assert payload["data"][0]["id"] == "fake-model"


def test_models_endpoint_rejects_when_api_key_missing(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.get("/v1/models")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_models_endpoint_allows_missing_api_key_when_key_system_disabled(fake_gateway, fake_logger):
    disabled_repo = FakeApiKeyRepository(config_data={}, force_enabled=False)
    client = build_test_client(disabled_repo, fake_gateway, fake_logger)

    response = client.get("/v1/models")

    assert response.status_code == 200
    assert response.json()["object"] == "list"


def test_chat_completion_rejects_when_api_key_missing(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 401
    payload = response.json()
    assert "error" in payload
    assert payload["error"]["message"] == "無效的 API 金鑰"
    assert "detail" not in payload
    assert len(fake_logger.entries) > 0
    last_entry = fake_logger.entries[-1]
    assert last_entry["is_valid"] is False


def test_chat_completion_rejects_when_api_key_invalid(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer invalid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 401
    payload = response.json()
    assert "error" in payload
    assert payload["error"]["message"] == "無效的 API 金鑰"
    assert "detail" not in payload
    # 驗證無效的認證嘗試被記錄到審計追蹤
    assert len(fake_logger.entries) > 0
    # 檢查最後一次記錄是無效的認證
    last_entry = fake_logger.entries[-1]
    assert last_entry["is_valid"] is False
    assert last_entry["api_key"] == "invalid-key"


def test_chat_completion_nonstream_contract(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}], "stream": False},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "chat.completion"
    assert "choices" in payload
    assert "usage" in payload
    assert payload["choices"][0]["message"]["role"] == "assistant"


def test_chat_completion_stream_contract(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}], "stream": True},
    ) as response:
        body = b"".join(response.iter_bytes()).decode("utf-8")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "data: [DONE]" in body


def test_chat_completion_upstream_error_nonstream_openai_format(fake_repo, fake_gateway, fake_logger):
    async def failing_nonstream(_req):
        raise UpstreamServiceError(
            status_code=502,
                backend="openrouter",
            body="upstream failed",
        )

    fake_gateway.chat_completions_nonstream = failing_nonstream
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}], "stream": False},
    )
    assert response.status_code == 502
    payload = response.json()
    assert payload["error"]["message"] == "upstream failed"
    assert payload["error"]["type"] == "server_error"
    assert "detail" not in payload


def test_chat_completion_upstream_error_stream_is_a_reply_for_copilot(fake_repo, fake_gateway, fake_logger):
    async def failing_stream(_req):
        raise UpstreamServiceError(
            status_code=502,
                backend="openrouter",
            body="upstream failed",
        )
        yield b""  # pragma: no cover

    fake_gateway.chat_completions_stream = failing_stream
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key", "User-Agent": "GitHubCopilotChat/0.62.0"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}], "stream": True},
    ) as response:
        body = b"".join(response.iter_bytes()).decode("utf-8")
        assert response.status_code == 200
        assert "choices" in body
        assert "upstream failed" in body
        assert "data: [DONE]" in body


def test_chat_completion_upstream_string_error_json_body(fake_repo, fake_gateway, fake_logger):
    async def failing_nonstream(_req):
        raise UpstreamServiceError(
            status_code=402,
            backend="ollama_cloud",
            body='{"error":"this model uses extra usage only and your extra usage balance is empty"}',
        )

    fake_gateway.chat_completions_nonstream = failing_nonstream
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "hello"}], "stream": False},
    )
    assert response.status_code == 402
    assert "extra usage balance is empty" in response.json()["error"]["message"]


def test_chat_completion_rejects_empty_content(fake_repo, fake_gateway, fake_logger):
    """驗證 content 不能為空字符串 - API 契約強制執行非空內容。"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": ""}]},
    )
    _assert_malformed_body_refusal(response, param="messages[0]", message="訊息內容不能為空")


def test_chat_completion_rejects_null_content(fake_repo, fake_gateway, fake_logger):
    """驗證 content 不能為 null - API 契約不允許可選的內容欄位。"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": None}]},
    )
    _assert_malformed_body_refusal(response, param="messages[0]", message="訊息內容不能為空")


def test_chat_completion_with_openai_text_format(fake_repo, fake_gateway, fake_logger):
    """驗證支援 OpenAI 相容格式 - content 是包含 text 物件的陣列"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "What is this?"}],
                }
            ],
            "stream": False,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "chat.completion"
    assert payload["choices"][0]["message"]["role"] == "assistant"


def test_chat_completion_forwards_image_content_parts_unchanged(fake_repo, fake_gateway, fake_logger):
    """content 區塊陣列（文字、圖片、順序、detail）原樣交給上游"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    content = [
        {"type": "text", "text": "What's in"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQSkZJRg==", "detail": "high"}},
        {"type": "text", "text": "this image?"},
    ]
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": content}], "stream": False},
    )
    assert response.status_code == 200
    assert response.json()["object"] == "chat.completion"
    assert fake_gateway.last_nonstream_req is not None
    assert fake_gateway.last_nonstream_req.messages[0].content == content


def test_chat_completion_turns_older_images_field_into_image_parts(fake_repo, fake_gateway, fake_logger):
    """舊客戶端的頂層 images（純 base64、data URL、網址）變成該訊息的 image_url 區塊"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {
                    "role": "user",
                    "content": "What's in these images?",
                    "images": [
                        "/9j/4AAQSkZJRg==",
                        "iVBORw0KGgoAAAANSUhEUg==",
                        "data:image/webp;base64,UklGRiIAAABXRUJQ",
                        "https://example.com/cat.gif",
                        "AAAAunknown",
                    ],
                },
                {"role": "user", "content": [{"type": "text", "text": "and this"}], "images": ["R0lGODlhAQABAAAAACw="]},
            ],
            "stream": False,
        },
    )
    assert response.status_code == 200
    first, second = fake_gateway.last_nonstream_req.messages
    assert first.content == [
        {"type": "text", "text": "What's in these images?"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="}},
        {"type": "image_url", "image_url": {"url": "data:image/webp;base64,UklGRiIAAABXRUJQ"}},
        {"type": "image_url", "image_url": {"url": "https://example.com/cat.gif"}},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAAunknown"}},
    ]
    assert second.content == [
        {"type": "text", "text": "and this"},
        {"type": "image_url", "image_url": {"url": "data:image/gif;base64,R0lGODlhAQABAAAAACw="}},
    ]


def test_chat_completion_logs_image_message_text_without_image_bytes(fake_repo, fake_gateway, fake_logger):
    """有圖片的訊息只記錄文字，圖片位元組不進 log"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    image = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="}}
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "What's in"}, image, {"type": "text", "text": "this image?"}]},
                {"role": "user", "content": [image]},
            ],
            "stream": False,
        },
    )
    assert response.status_code == 200
    logged = fake_logger.entries[-1]["messages"]
    assert [message["content"] for message in logged] == ["What's in\nthis image?", ""]
    assert all(message["attachments"] == [{"kind": "image", "name": ""}] for message in logged)
    assert "image" in fake_logger.entries[-1]["message_preview"]
    assert "/9j/4AAQSkZJRg==" not in repr(fake_logger.entries)


def test_chat_completion_with_simple_text_format(fake_repo, fake_gateway, fake_logger):
    """驗證向後相容性 - content 仍可以是簡單字符串"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "chat.completion"


def test_chat_completion_forwards_tools_to_gateway(fake_repo, fake_gateway, fake_logger):
    """驗證 tools / tool_choice 會傳入 use case 與 gateway（domain 請求）。"""
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "天氣",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }
    ]
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [{"role": "user", "content": "台北天氣"}],
            "stream": False,
            "tools": tools,
            "tool_choice": "auto",
        },
    )
    assert response.status_code == 200
    assert fake_gateway.last_nonstream_req is not None
    assert fake_gateway.last_nonstream_req.extra["tools"] == tools
    assert fake_gateway.last_nonstream_req.extra["tool_choice"] == "auto"


def test_chat_completion_accepts_assistant_with_tool_calls_only(fake_repo, fake_gateway, fake_logger):
    """驗證 OpenAI 風格：assistant 僅含 tool_calls 時可通過驗證。"""
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {"role": "user", "content": "查天氣"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "get_weather", "arguments": '{"city":"TPE"}'},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_1", "content": "25C"},
            ],
            "stream": False,
        },
    )
    assert response.status_code == 200
    assert fake_gateway.last_nonstream_req is not None
    msgs = fake_gateway.last_nonstream_req.messages
    assert msgs[1].tool_calls is not None
    assert msgs[2].role == "tool"
    assert msgs[2].tool_call_id == "call_1"


def test_chat_completion_forwards_fields_the_router_does_not_read(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [{"role": "user", "content": "hello"}],
            "reasoning_effort": "high",
            "response_format": {"type": "json_object"},
            "parallel_tool_calls": False,
        },
    )
    assert response.status_code == 200
    assert fake_gateway.last_nonstream_req.extra == {
        "reasoning_effort": "high",
        "response_format": {"type": "json_object"},
        "parallel_tool_calls": False,
    }


def test_chat_completion_forwards_message_fields_the_router_does_not_read(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {"role": "assistant", "content": "thinking done", "reasoning_details": [{"type": "x"}]},
                {"role": "user", "content": "go on"},
            ],
        },
    )
    assert response.status_code == 200
    first, second = fake_gateway.last_nonstream_req.messages
    assert first.extra == {"reasoning_details": [{"type": "x"}]}
    assert second.extra == {}


def test_chat_completion_rejects_an_empty_messages_array(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": []},
    )
    _assert_malformed_body_refusal(response, param="messages", message="messages 不可為空")


def test_chat_completion_accepts_a_user_message_that_has_only_older_images(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {"role": "user", "content": "", "images": ["/9j/4AAQSkZJRg=="]},
                {"role": "user", "images": ["https://example.com/cat.gif"]},
            ],
        },
    )
    assert response.status_code == 200
    assert [message.content for message in fake_gateway.last_nonstream_req.messages] == [
        [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="}}],
        [{"type": "image_url", "image_url": {"url": "https://example.com/cat.gif"}}],
    ]
    assert "image" in fake_logger.entries[-1]["message_preview"]


def test_chat_completion_rejects_a_user_message_with_no_text_and_an_empty_images_array(
    fake_repo, fake_gateway, fake_logger
):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "user", "content": "", "images": []}]},
    )
    _assert_malformed_body_refusal(response, param="messages[0]", message="訊息內容不能為空")


def test_chat_completion_rejects_a_system_message_that_has_only_older_images(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"model": "fake-model", "messages": [{"role": "system", "content": "", "images": ["/9j/4AAQSkZJRg=="]}]},
    )
    _assert_malformed_body_refusal(response, param="messages[0]", message="訊息內容不能為空")
    assert "/9j/4AAQSkZJRg==" not in response.text


def test_chat_completion_malformed_body_never_echoes_the_conversation(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={
            "model": "fake-model",
            "messages": [
                {"role": "user", "content": "我的秘密作業答案是 42"},
                {"role": "assistant", "content": ""},
            ],
        },
    )
    _assert_malformed_body_refusal(response, param="messages[1]")
    assert "秘密作業" not in response.text
    assert "42" not in response.text


def test_chat_completion_with_a_missing_model_names_the_field(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key"},
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    _assert_malformed_body_refusal(response, param="model", message="缺少必填欄位 model")
    assert "hello" not in response.text


def test_chat_completion_with_a_body_that_is_not_json_is_a_400(fake_repo, fake_gateway, fake_logger):
    client = build_test_client(fake_repo, fake_gateway, fake_logger)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer valid-key", "Content-Type": "application/json"},
        content=b'{"model": "fake-model", "messages": [secret',
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"] is None
    assert error["message"] == "請求內容不是有效的 JSON"
    assert "secret" not in response.text
