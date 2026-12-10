"""Short random IDs."""

import uuid


def new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:8]
