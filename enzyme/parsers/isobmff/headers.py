from .core import Box

__all__ = ["read_header", "read_track_header"]


def read_header(box: Box) -> tuple[int, int, int]:
    """Read the creation time, the timescale and the duration of `mvhd` or `mdhd`"""
    version = box.read(0, 1)[0]
    created, timescale, duration = box.unpack(">Q8xLQ" if version == 1 else ">L4xLL", 4)
    # All ones: unknown
    if duration == (2**64 - 1 if version == 1 else 2**32 - 1):
        duration = 0
    return created, timescale, duration


def read_track_header(tkhd: Box) -> tuple[bool, int]:
    """Return whether the track is enabled, and its number"""
    version, flags = tkhd.unpack(">B2xB")
    return bool(flags & 1), tkhd.unpack(">L", 20 if version == 1 else 12)[0]
