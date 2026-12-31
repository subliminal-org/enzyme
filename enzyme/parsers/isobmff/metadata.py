from collections.abc import Iterator

from .core import Box
from .languages import is_macintosh_language

__all__ = ["read_metadata", "read_name", "read_text"]


def read_text(data: bytes, language: int | None = None) -> str:
    """`language` is a code of a QuickTime file, that can imply a Macintosh encoding."""
    if data[:2] in (b"\xfe\xff", b"\xff\xfe"):
        return data.decode("utf-16", "replace").rstrip("\0")
    try:
        text = data.decode()
    except UnicodeDecodeError:
        is_macintosh = language is not None and is_macintosh_language(language)
        text = data.decode("mac-roman") if is_macintosh else data.decode("utf-8", "replace")
    return text.rstrip("\0")


def read_name(box: Box) -> str:
    """`box` is `titl` or `tnam`: a language comes before the text."""
    return read_text(box.read(6))


def _read_data(item):
    data = item.find("data")
    kind = data.unpack(">L")[0] if data else None
    if data is None or kind not in (1, 2):
        return None
    if kind == 2:
        return data.read(8).decode("utf-16-be", "replace").rstrip("\0")
    return read_text(data.read(8))


def read_metadata(moov: Box) -> Iterator[tuple[str, str]]:
    """Give the name and the text of each item, the name being a box type or a key."""
    udta = moov.find("udta")
    for box in udta.children() if udta else ():
        if box.type.startswith("\xa9") and box.size >= 4:
            size, language = box.unpack(">HH")
            text = box.read(4, max(min(size, box.size - 4), 0))
            if is_macintosh_language(language):
                yield box.type, text.decode("mac-roman").rstrip("\0")
            else:
                yield box.type, read_text(text)
        elif box.type == "titl":
            yield box.type, read_name(box)
    for meta in (udta and udta.find("meta"), moov.find("meta")):
        if meta:
            yield from _read_meta(meta)


def _read_meta(meta):
    # A box with a version in ISO files, without one in QuickTime files
    boxes = {box.type: box for box in meta.children(4 if meta.read(0, 4) == bytes(4) else 0)}
    if "ilst" not in boxes:
        return
    keys = [box.read().decode("utf-8", "replace") for box in boxes["keys"].children(8)] if "keys" in boxes else None
    for item in boxes["ilst"].children():
        name = item.type
        if keys is not None:
            index = int.from_bytes(name.encode("latin-1"))
            if not 0 < index <= len(keys):
                continue
            name = keys[index - 1]
        if text := _read_data(item):
            yield name, text
