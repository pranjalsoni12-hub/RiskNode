"""Admin token gate for training-eligible feedback.

There is no identity provider. Marking a Verify/Overrule/Flag as training data (STaR and GEPA
read only `training_eligible` rows) requires `Authorization: Bearer <ADMIN_FEEDBACK_TOKEN>`.
The check fails closed: with the token unset or shorter than MIN_TOKEN_CHARS, nothing can be
marked eligible. Ordinary feedback stays anonymous.
"""

from __future__ import annotations

import hmac
import os

MIN_TOKEN_CHARS = 32


def admin_token_valid(authorization: str | None, env: dict | None = None) -> bool:
    expected = (env if env is not None else os.environ).get("ADMIN_FEEDBACK_TOKEN", "")
    if len(expected) < MIN_TOKEN_CHARS or not authorization:
        return False
    scheme, _, presented = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(presented.strip().encode(), expected.encode())
