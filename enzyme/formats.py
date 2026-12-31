from typing import BinaryIO

from .exceptions import UnknownFormatError
from .mkv import MKV
from .mp4 import MP4

__all__ = ["parse"]

# Old QuickTime files have no `ftyp`: they start with any of the others
MP4_BOXES = (
    *(b"ftyp", b"styp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot"),
    *(b"uuid", b"udta", b"meta", b"junk", b"prfl", b"PICT"),
)


def parse(stream: BinaryIO) -> MKV | MP4:
    position = stream.tell()
    start = stream.read(8)
    stream.seek(position)
    if start.startswith(b"\x1a\x45\xdf\xa3"):
        return MKV(stream)
    if start[4:] in MP4_BOXES:
        return MP4(stream)
    raise UnknownFormatError("Neither a Matroska nor an MP4 file")
