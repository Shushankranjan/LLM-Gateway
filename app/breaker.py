import math
import uuid
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "lua"
ACQUIRE = (ROOT / "breaker_acquire.lua").read_text()
FINISH = (ROOT / "breaker_finish.lua").read_text()


@dataclass
class Permit:
    client: object
    provider: str
    settings: object
    token: str = ""

    @property
    def keys(self):
        return [f"breaker:{self.provider}:{suffix}" for suffix in ("failures", "open", "trial")]

    async def finish(self, outcome):
        await self.client.eval(FINISH, 3, *self.keys, self.token, outcome,
                               self.settings.breaker_failures,
                               math.ceil(self.settings.breaker_open * 1000))


async def acquire(client, provider, settings):
    permit = Permit(client, provider, settings)
    token = uuid.uuid4().hex
    result = await client.eval(ACQUIRE, 3, *permit.keys, settings.breaker_failures,
                               token, math.ceil(settings.total_timeout * 1000))
    if not result:
        return None
    if result == 2:
        permit.token = token
    return permit
