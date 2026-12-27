"""Finds images in the messages of a log and puts a short stand-in in their place."""

import base64
import binascii
import re
from typing import Any

IMAGE_LABEL = "（圖片，未儲存）"
_IMAGE_PART_TYPES = frozenset({"image", "image_url", "input_image"})

# JSON can escape a slash as "\/" and a new line as "\n".
_FIRST_LINE = r"(?P<data>(?:[A-Za-z0-9+/=_%-]|\\{1,3}/){40,}+)"
# A line can be indented or quoted ("> "), and can have spaces at its end.
_LINE_BREAK = r"(?:[ \t]{0,100}(?:\r?\n|(?:\\{1,3}r)?\\{1,3}n)(?:[ \t>]|\\{1,3}t){0,100})"
_DATA_URL_START = (
    rf"(?i:data:image\\{{0,3}}/[\w.+-]{{1,50}}(?:;[\w=.+-]{{1,50}}){{0,5}};base64,){_LINE_BREAK}?"
)
# Without a data URL, the data must start as a PNG, JPEG, GIF or WebP file does.
_BARE_START = (
    r"(?:(?<![A-Za-z0-9+/])|(?<=\\[nrt]))"
    r"(?=iVBORw0KGgo|\\{0,3}/9j\\{0,3}/|_9j_|R0lGOD|UklGR[A-Za-z0-9+/_-]{7}RUJQ)"
)
_IMAGE_IN_TEXT = re.compile(rf"(?:{_DATA_URL_START}|{_BARE_START}){_FIRST_LINE}")
_NEXT_LINE = re.compile(rf"{_LINE_BREAK}(?P<data>(?:[A-Za-z0-9+/_-]|\\{{1,3}}/)*+={{0,2}})(?=[\s\"'\\)]|$)")
_FILE_ENDS = ((b"\x89PNG", b"IEND\xaeB`\x82"), (b"\xff\xd8", b"\xff\xd9"), (b"GIF8", b"\x00;"))
_URL_SAFE_TO_STANDARD = str.maketrans("-_", "+/", "\\")


def without_images(value: Any) -> Any:
    """The same value with IMAGE_LABEL where an image was: an image part, or base64 inside text."""
    if isinstance(value, str):
        return _text_without_images(value)
    if isinstance(value, list):
        return [without_images(item) for item in value]
    if isinstance(value, dict):
        part_type = value.get("type")
        if isinstance(part_type, str) and part_type in _IMAGE_PART_TYPES:
            return {"type": "text", "text": IMAGE_LABEL}
        return {key: without_images(item) for key, item in value.items()}
    return value


def _text_without_images(text: str) -> str:
    kept: list[str] = []
    position = 0
    while match := _IMAGE_IN_TEXT.search(text, position):
        kept += [text[position:match.start()], IMAGE_LABEL]
        position = _image_end(text, match)
    return "".join([*kept, text[position:]])


def _image_end(text: str, first_line: re.Match[str]) -> int:
    """Where the image ends. Some encoders wrap the data: full lines of one width, then a shorter last line.

    A short line of text can look like that last line, so it counts only when it completes the image.
    """
    data = first_line["data"].translate(_URL_SAFE_TO_STANDARD)
    start, tail, length, width = data[:16], data[-20:], len(data), len(data)
    end = first_line.end()
    wrapped = False
    while match := _NEXT_LINE.match(text, end):
        complete = _is_complete(start, tail, length)
        only_padding = not match["data"].strip("=")
        separator = not match["data"].strip("-_" if complete else "-")
        if separator or (complete and not wrapped and not only_padding):
            break
        line = match["data"].translate(_URL_SAFE_TO_STANDARD)
        next_tail, next_length = (tail + line)[-20:], length + len(line)
        if len(line) >= 40 and (len(line) == width or (not wrapped and len(line) > width)):
            tail, length, width, end, wrapped = next_tail, next_length, len(line), match.end(), True
            continue
        if (only_padding or not complete) and len(line) < width and _is_complete(start, next_tail, next_length):
            end = match.end()
        break
    return end


def _is_complete(start: str, tail: str, length: int) -> bool:
    """Whether base64 data of this length, with this start and tail, is a whole image file."""
    if tail.endswith("="):
        return length % 4 == 0
    extra = length % 4
    try:
        first = base64.b64decode(start[:16])
        last = base64.b64decode(tail[-(12 + extra):] + "=" * (-extra % 4))
    except binascii.Error:
        return False
    if first[:4] == b"RIFF":
        return length * 3 // 4 >= int.from_bytes(first[4:8], "little") + 8
    return any(first.startswith(head) and last.endswith(ending) for head, ending in _FILE_ENDS)
