__all__ = [
    "Error",
    "MalformedMKVError",
    "MalformedMP4Error",
    "ParserError",
    "ReadError",
    "SizeError",
    "UnknownFormatError",
]


class Error(Exception):
    pass


class MalformedMKVError(Error):
    pass


class MalformedMP4Error(Error):
    pass


class UnknownFormatError(Error):
    pass


class ParserError(Error):
    pass


class ReadError(ParserError):
    pass


class SizeError(ParserError):
    """The size of the data is not possible for the type of the element"""

    pass
