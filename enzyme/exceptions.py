__all__ = ["Error", "LimitError", "MalformedMKVError", "ParserError", "ReadError", "SizeError"]


class Error(Exception):
    pass


class MalformedMKVError(Error):
    pass


class ParserError(Error):
    pass


class ReadError(ParserError):
    """The data ends too early, or was never written"""

    pass


class LimitError(ParserError):
    """Reading more could take too much memory or time"""

    pass


class SizeError(ParserError):
    """The size of the data is not possible for the type of the element"""

    pass
