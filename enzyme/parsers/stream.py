import errno
import io
from typing import BinaryIO

from ..exceptions import ReadError


def seek(stream: BinaryIO, offset: int, whence: int = io.SEEK_SET) -> None:
    try:
        stream.seek(offset, whence)
    # The error for a position that is too large depends on the kind of stream and on the file system
    except (OverflowError, ValueError, OSError) as e:
        if isinstance(e, OSError) and e.errno != errno.EINVAL:
            raise
        raise ReadError(f"Cannot seek to {offset}") from e


def read_available(stream: BinaryIO, size: int) -> bytes:
    try:
        return stream.read(size)
    except (MemoryError, OverflowError, OSError) as e:
        if isinstance(e, OSError) and e.errno != errno.EINVAL:
            raise
        raise ReadError(f"Cannot read {size} bytes") from e


def read(stream: BinaryIO, size: int) -> bytes:
    data = read_available(stream, size)
    if len(data) < size:
        raise ReadError(f"Less than {size} bytes read ({len(data)})")
    return data
