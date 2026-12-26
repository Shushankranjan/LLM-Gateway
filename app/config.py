import math
import os
from dataclasses import dataclass


def seconds(name, default):
    value = float(os.getenv(name, default))
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be positive and finite")
    return value


@dataclass(frozen=True)
class Settings:
    provider_timeout: float
    total_timeout: float
    breaker_failures: int
    breaker_open: float

    @classmethod
    def from_env(cls):
        failures = int(os.getenv("BREAKER_FAILURES", "5"))
        if failures < 1:
            raise ValueError("BREAKER_FAILURES must be positive")
        return cls(seconds("PROVIDER_TIMEOUT_S", "10"), seconds("TOTAL_TIMEOUT_S", "25"),
                   failures, seconds("BREAKER_OPEN_S", "30"))
