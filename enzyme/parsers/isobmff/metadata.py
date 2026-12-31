from .core import Box

__all__ = ["read_metadata", "read_text"]


def read_text(data: bytes) -> str:
    # UTF-8, unless it starts with the byte order mark of UTF-16
    if data[:2] in (b"\xfe\xff", b"\xff\xfe"):
        return data.decode("utf-16", "replace").rstrip("\0")
    return data.decode("utf-8", "replace").rstrip("\0")


def _read_data(item):
    """Read the text of an item of `ilst`"""
    data = item.find("data")
    if data is None or data.unpack(">L")[0] not in (1, 2):
        return None
    if data.unpack(">L")[0] == 2:
        return data.read(8).decode("utf-16-be", "replace").rstrip("\0")
    return read_text(data.read(8))


def read_metadata(moov: Box) -> dict[str, str]:
    metadata = {}
    udta = moov.find("udta")
    for box in udta.children() if udta else ():
        if box.type.startswith("\xa9") and box.size >= 4:
            size, language = box.unpack(">HH")
            text = box.read(4, max(min(size, box.size - 4), 0))
            is_macintosh = language < 0x400 or language == 0x7FFF
            metadata[box.type] = text.decode("mac-roman").rstrip("\0") if is_macintosh else read_text(text)
    for meta in (udta and udta.find("meta"), moov.find("meta")):
        if meta is None:
            continue
        # A box with a version in ISO files, without one in QuickTime files
        offset = 0 if meta.size >= 8 and meta.read(4, 4) == b"hdlr" else 4
        boxes = {box.type: box for box in meta.children(offset)}
        if "ilst" not in boxes:
            continue
        keys = [box.read().decode("utf-8", "replace") for box in boxes["keys"].children(8)] if "keys" in boxes else None
        for item in boxes["ilst"].children():
            name = item.type
            if keys is not None:
                index = int.from_bytes(name.encode("latin-1"))
                if not 0 < index <= len(keys):
                    continue
                name = keys[index - 1]
            if text := _read_data(item):
                metadata[name] = text
    return metadata
