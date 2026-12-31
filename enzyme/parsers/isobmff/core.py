import io
from collections.abc import Iterator
from struct import calcsize, unpack
from typing import Any, BinaryIO

from ...exceptions import ReadError
from ..stream import read, seek

__all__ = ["Box", "parse"]


class Box:
    """`position` and `size` are those of the content, which is only read on demand."""

    def __init__(self, stream: BinaryIO, type: str, position: int, size: int):
        self.stream = stream
        self.type = type
        self.position = position
        self.size = size

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.type}, {self.size}]>"

    def read(self, offset: int = 0, size: int | None = None) -> bytes:
        if size is None:
            size = max(self.size - offset, 0)
        if offset + size > self.size:
            raise ReadError(f"No {size} bytes at {offset} in {self.type}")
        seek(self.stream, self.position + offset)
        return read(self.stream, size)

    def unpack(self, format: str, offset: int = 0) -> tuple[Any, ...]:
        return unpack(format, self.read(offset, calcsize(format)))

    def children(self, offset: int = 0) -> Iterator["Box"]:
        return _parse(self.stream, self.position + offset, self.position + self.size)

    def find(self, *types: str) -> "Box | None":
        """Follow the first box of each type, one level at a time."""
        box = self
        for type in types:
            box = next((b for b in box.children() if b.type == type), None)
            if box is None:
                return None
        return box

    def get(self, *types: str) -> "Box":
        box = self.find(*types)
        if box is None:
            raise ReadError(f"No {'/'.join(types)} in {self.type}")
        return box


def parse(stream: BinaryIO) -> Iterator[Box]:
    start = stream.tell()
    seek(stream, 0, io.SEEK_END)
    return _parse(stream, start, stream.tell(), top_level=True)


def _parse(stream, position, end, top_level=False):
    while end - position >= 8:
        seek(stream, position)
        size, type = unpack(">L4s", read(stream, 8))
        header_size = 8
        if size == 0:
            # The last box can go up to the end of the file. In QuickTime files, zeros also end a list of boxes
            if not top_level:
                return
            size = end - position
        elif size == 1:
            size = unpack(">Q", read(stream, 8))[0]
            header_size = 16
        if size < header_size:
            raise ReadError(f"Invalid size of {type!r}: {size}")
        # The last boxes of a truncated file are incomplete, and can end inside of a header of 16 bytes
        size = max(min(size, end - position), header_size)
        yield Box(stream, type.decode("latin-1"), position + header_size, size - header_size)
        position += size
