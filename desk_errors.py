"""Exception text can carry business values. Show and log the type or a fixed code only."""

import logging
import re
import sys

CODE = re.compile(r"[a-z]{2,}(?:_[a-z0-9]+)*")


def code(exc):
    """A fixed technical label from the first token of the message, else 'error'."""
    head = str(exc).split(" ", 1)[0]
    return head if len(head) <= 40 and CODE.fullmatch(head) else "error"


def kind(exc_info):
    if exc_info is True:
        exc_info = sys.exc_info()
    if isinstance(exc_info, BaseException):
        return type(exc_info).__name__
    if isinstance(exc_info, tuple) and exc_info and exc_info[0]:
        return exc_info[0].__name__
    return "Exception"


def install():
    """Replace message, arguments and traceback of every logged exception by its type.

    Applies to all loggers, including ones created later, because it wraps the record
    factory. Calling it again changes nothing.
    """
    factory = logging.getLogRecordFactory()
    if getattr(factory, "desk_errors", False):
        return

    def scrubbing(name, level, fn, lno, msg, args, exc_info, *rest, **kw):
        if exc_info:
            msg = f"{str(msg).split('%', 1)[0].rstrip(' :')} [{kind(exc_info)}]"
            args, exc_info = (), None
        return factory(name, level, fn, lno, msg, args, exc_info, *rest, **kw)

    scrubbing.desk_errors = True
    logging.setLogRecordFactory(scrubbing)
