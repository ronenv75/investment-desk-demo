"""Effective Streamlit security settings. Fail closed; never echo a value."""

APPROVED = {
    "server.address": lambda v: v in ("127.0.0.1", "localhost"),
    "browser.gatherUsageStats": lambda v: v is False,
    "client.showErrorDetails": lambda v: v == "none",
    "logger.level": lambda v: isinstance(v, str) and v.lower() == "warning",
}


def violations(get=None):
    """Option names whose effective value is missing or not approved."""
    if get is None:
        from streamlit import config

        get = config.get_option
    bad = []
    for option, ok in APPROVED.items():
        try:
            good = ok(get(option))
        except (KeyError, TypeError, ValueError, AttributeError):
            good = False
        if not good:
            bad.append(option)
    return bad


def verify(get=None):
    bad = violations(get)
    if bad:
        raise ValueError(f"security {','.join(bad)}")
