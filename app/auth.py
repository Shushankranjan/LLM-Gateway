import hashlib
from dataclasses import dataclass

from app.budget import budget_micros


@dataclass
class Identity:
    app: str
    rpm: int
    budget: int


async def authenticate(request):
    authorization = request.headers.get("Authorization", "")
    scheme, separator, key = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not key or " " in key:
        return None
    digest = hashlib.sha256(key.encode()).hexdigest()
    values = await request.app.state.redis.hgetall(f"key:{digest}")
    if not values:
        return None
    values = {k.decode() if isinstance(k, bytes) else k:
              v.decode() if isinstance(v, bytes) else v for k, v in values.items()}
    identity = Identity(values["app"], int(values["rpm"]), budget_micros(values["budget_usd"]))
    if not identity.app or identity.rpm < 1:
        raise ValueError("Invalid key configuration")
    return identity
