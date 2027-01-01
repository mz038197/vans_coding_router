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
    if kind is None and "content" not in part:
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


# The Copilot runtime in VS Code writes a line break after <ide_selection> and <system_reminder>.
# A tag without it is text of the student. The selection ends at its closing fence, because the
# selected text can contain the closing tag.
_COPILOT = re.compile(
    r"```.*?```|~~~.*?~~~"
    r"|<tagged_files>(?P<tagged>(?:(?!<tagged_files>).)*?)</tagged_files>"
    r"|<attachment(?=\s)(?P<attributes>[^>]*?)(?:/\s*>|>.*?</attachment\s*>)"
    r"|<ide_selection>[ \t]*\r?\n(?:[^\n<]*\n)*?File: (?P<selected>[^\n]+)\n"
    r"(?:```.*?\n```(?:\s*\nNote: [^\n]*)?\s*</ide_selection>|.*?</ide_selection>)"
    r"|(?P<reminder><system_reminder>[ \t]*\r?\n.*?</system_reminder>)",
    re.I | re.S,
)
_COPILOT_TAG = re.compile(r"<(?:attachment|ide_selection|system_reminder|tagged_files)", re.I)
# Copilot reports directory counts, file sizes and read errors in place of line counts.
_TAGGED_FILE = re.compile(
    r"""
    \s*[*-][ \t]+(?P<path>[^\r\n]+?)
    (?:
        [ ]\( (?: \d+[ ]items? | (?:lines?[ ]\d+(?:-\d+)?[ ]of[ ])?\d+[ ]lines?
                 | large[ ]file:[ ]\d+(?:\.\d+)?MB | error:[ ][^\r\n]*? ) \)
        (?=\s+[*-][ \t]|\s*$)
      | (?=[ \t]*(?:\r?\n|$)|[ \t]+\*[ \t])  # A bare path ends at a line break or another bullet.
    )
    """,
    re.VERBOSE,
)
_SNAPSHOT = re.compile(r"(?:^|/)agentSessionData/[^/]+/attachments/[^/]+/[^/]+$", re.I)
_SELECTED_LINES = re.compile(r"\s+\(lines? [^()]*\)\s*$")
_ATTRIBUTE = re.compile(r"""(?i)\s(filepath|id|filename)=["']([^"']+)["']""")
_CODEX_IMAGE = re.compile(r'<image(?: name=\[Image #\d+\](?: path="([^"]*)")?)?>')


def _tagged_files(body: str) -> list[dict[str, str]]:
    files = []
    end = 0
    while item := _TAGGED_FILE.match(body, end):
        path = item["path"].replace("\\", "/").rstrip("/")
        file = _attachment("file", {"filePath": path})
        # VS Code saves the implicit "file:" label with ":" replaced by "_".
        if _SNAPSHOT.search(path):
            file["name"] = file["name"].removeprefix("file_")
        files.append(file)
        end = item.end()
    return [] if body[end:].strip() else files


def _copilot_text(text: str, attachments: list[dict[str, str]]) -> str:
    def replace(match: re.Match[str]) -> str:
        if match.lastgroup is None:  # A fenced code sample.
            return match[0]
        attrs = {key.lower(): value for key, value in _ATTRIBUTE.findall(match["attributes"] or "")}
        if match["attributes"] is not None and not attrs:  # A literal tag without Copilot attachment metadata.
            return match[0]
        before = text[match.start() - 1:match.start()]
        after = text[match.end():match.end() + 1]
        if before in ("'", '"', "`") and before == after:
            return match[0]
        if match["tagged"] is not None:
            files = _tagged_files(match["tagged"])
            if not files:
                return match[0]
            attachments.extend(files)
            return ""
        if match["reminder"]:
            return ""
        if match["selected"]:
            attachments.append(_attachment("file", {"filePath": _SELECTED_LINES.sub("", match["selected"])}))
            return ""
        attachments.append(_attachment("file", {
            "filePath": attrs.get("filepath"),
            "filename": attrs.get("filename"),
            "name": attrs.get("id", "").removeprefix("prompt:"),
        }))
        return ""

    return _COPILOT.sub(replace, text) if _COPILOT_TAG.search(text) else text


def _text(part: Any) -> str:
    value = part.get("text") if isinstance(part, dict) else part
    return value if isinstance(value, str) else ""


def chat_log_parts(content: str | list[Any]) -> str | list[Any]:
    """Chat logs omit other blocks, even when there is no text to display."""
    if isinstance(content, str):
        return content
    return [
        part for part in content
        if isinstance(part, str) or isinstance(part, dict) and (
            part.get("type") in ("text", "input_text", "output_text") or _part_attachment(part)
        )
    ] or ""


def split_attachments(msg: dict[str, Any], role: str) -> tuple[Any, list[dict[str, str]]]:
    content = msg.get("content")
    if attachment := _part_attachment(msg):
        return "", [attachment]
    if role == "attachment" and (msg.get("filePath") or msg.get("file_path") or msg.get("role") == "attachment"):
        return "", [_attachment("file", msg)]
    parts = content if isinstance(content, list) else [content]
    attachments: list[dict[str, str]] = []
    kept = []
    changed = False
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
            shown = _copilot_text(text, attachments)
            if shown != text:
                changed = True
                shown = shown.strip("\r\n")  # The line breaks that separated the removed text.
            if not shown.strip():
                continue
            part = shown
        kept.append(part)
    if not attachments and not changed:
        return content, []
    return kept or "", attachments
