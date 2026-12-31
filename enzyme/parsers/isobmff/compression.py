import io
import zlib

from ...exceptions import ReadError
from .core import Box, parse

__all__ = ["decompress_moov"]

# Of the compressed and of the decompressed `moov`
MAX_SIZE = 16 * 1024 * 1024


def decompress_moov(moov: Box) -> Box:
    """Return the same box when it is not compressed."""
    cmov = moov.find("cmov")
    if cmov is None:
        return moov
    algorithm = cmov.get("dcom").read(0, 4)
    cmvd = cmov.get("cmvd")
    if algorithm != b"zlib" or cmvd.size > MAX_SIZE:
        raise ReadError(f"Cannot decompress the {cmvd.size} bytes of cmvd with {algorithm!r}")
    try:
        data = zlib.decompressobj().decompress(cmvd.read(4), MAX_SIZE)
    except zlib.error as e:
        raise ReadError(f"Cannot decompress cmvd: {e}") from e
    for box in parse(io.BytesIO(data)):
        if box.type == "moov":
            return box
    raise ReadError("No moov in cmvd")
