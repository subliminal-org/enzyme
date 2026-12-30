__all__ = ["Error", "MalformedMKVError", "ParserError", "ReadError", "SizeError"]


class Error(Exception):
    pass


class MalformedMKVError(Error):
    pass


class ParserError(Error):
    pass


class ReadError(ParserError):
    pass


class SizeError(ParserError):
    """The size of the data is not possible for the type of the element"""

    pass
