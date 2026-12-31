"""Issuer holdings by exact bank name, without netting or imputing missing data."""

import re

_SUFFIX = re.compile(r"""(.+) אג(?:["״“”„]|['׳‘’]{2})?ח [א-ת]{1,2}""")


def identify(name):
    if not isinstance(name, str):
        return None
    match = _SUFFIX.fullmatch(" ".join(name.split()))
    return match[1] if match else None
