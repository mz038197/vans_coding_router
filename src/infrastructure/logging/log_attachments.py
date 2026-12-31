"""Keep the text and ordered attachment names of a message, without changing the request."""

import re
from typing import Any

from src.infrastructure.logging.log_images import IMAGE_PART_TYPES


def _attachment(kind: str, fields: dict[str, Any]) -> dict[str, str]:
    for key in ("filename", "file_name", "filePath", "file_path", "name"):
        value = fields.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        path = value.strip().replace("\\", "/")
        if re.match(r"(?i)^(?:[a-z]+://|data:|blob:)", path):
            continue
        name = path.rsplit("/", 1)[-1].strip()
        if name:
            return {"kind": kind, "name": name}
    return {"kind": kind, "name": ""}


def _part_attachment(part: dict[str, Any]) -> dict[str, str] | None:
    kind = part.get("type")
    if kind is None:
        if "file" in part or "file_data" in part or "file_url" in part:
            kind = "file"
        elif "image_url" in part:
            kind = "image_url"
    if not isinstance(kind, str):
        return None
    if kind == "attachment" and isinstance(part.get("id"), str):
        part = {**part, "name": part.get("name") or part["id"].removeprefix("prompt:")}
    if kind in IMAGE_PART_TYPES:
        image = part.get("image_url")
        return _attachment("image", {**part, **image} if isinstance(image, dict) else part)
    if kind in ("input_file", "file", "attachment", "document"):
        file = part.get("file")
        return _attachment("file", {**part, **file} if isinstance(file, dict) else part)
    return None


_COPILOT = re.compile(r"<attachment\b([^>]*?)(?:/\s*>|>.*?</attachment\s*>)", re.I | re.S)
_ATTRIBUTE = re.compile(r"""(?i)\b(filepath|id|filename)=["']([^"']+)["']""")
_CODEX_IMAGE = re.compile(r'<image(?: name=\[Image #\d+\](?: path="([^"]*)")?)?>')


def _copilot_text(text: str, attachments: list[dict[str, str]]) -> str:
    def replace(match: re.Match[str]) -> str:
        attrs = {key.lower(): value for key, value in _ATTRIBUTE.findall(match[1])}
        attachments.append(_attachment("file", {
            "filePath": attrs.get("filepath"),
            "filename": attrs.get("filename"),
            "name": attrs.get("id", "").removeprefix("prompt:"),
        }))
        return ""

    return _COPILOT.sub(replace, text)


def _text(part: Any) -> str:
    value = part.get("text") if isinstance(part, dict) else part
    return value if isinstance(value, str) else ""


def split_attachments(msg: dict[str, Any], role: str) -> tuple[Any, list[dict[str, str]]]:
    content = msg.get("content")
    if attachment := _part_attachment(msg):
        return "", [attachment]
    if role == "attachment" and (msg.get("filePath") or msg.get("file_path") or msg.get("role") == "attachment"):
        return "", [_attachment("file", msg)]
    parts = content if isinstance(content, list) else [content]
    attachments: list[dict[str, str]] = []
    kept = []
    index = 0
    while index < len(parts):
        part = parts[index]
        index += 1
        if isinstance(part, dict) and (attachment := _part_attachment(part)):
            attachments.append(attachment)
            continue
        text = _text(part)
        if role in ("user", "attachment") and text:
            # Codex puts the local path in the text part immediately before the image.
            marker = _CODEX_IMAGE.fullmatch(text)
            if marker and index + 1 < len(parts) and _text(parts[index + 1]) == "</image>":
                image = parts[index]
                if isinstance(image, dict) and image.get("type") in ("input_image", "image_url", "image"):
                    attachments.append(_attachment("image", {**image, "filePath": marker[1]}))
                    index += 2
                    continue
            text = _copilot_text(text, attachments)
            if not text.strip():
                continue
            part = text
        kept.append(part)
    if not attachments:
        return content, []
    return kept or "", attachments
