"""Local synthetic dashboard report archive and correction staging."""

import json
from hashlib import sha256
from pathlib import Path

from financial import issuers


def digest(value):
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def rules():
    root = Path(__file__).parent
    return {
        name: sha256((root / name).read_text(encoding="utf-8-sig").encode()).hexdigest()
        for name in (
            "financial/engine.py",
            "financial/analytics.py",
            "financial/metrics.py",
            "alerts/engine.py",
        )
    }


def issuer_rules():
    return sha256(
        Path(issuers.__file__).read_text(encoding="utf-8-sig").encode()
    ).hexdigest()
