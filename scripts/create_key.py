"""Create a gateway key and store only its hash in Redis."""
import argparse
import hashlib
import os
import secrets
from decimal import Decimal, InvalidOperation

import redis


def positive_decimal(value: str) -> Decimal:
    try:
        result = Decimal(value)
        if not result.is_finite() or result <= 0:
            raise ValueError
        return result
    except (InvalidOperation, ValueError):
        raise argparse.ArgumentTypeError("must be a positive finite number") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True)
    parser.add_argument("--rpm", type=int, required=True)
    parser.add_argument("--budget-usd", type=positive_decimal, required=True)
    args = parser.parse_args()
    if not args.app.strip() or args.rpm < 1:
        parser.error("app must be nonempty and rpm must be positive")
    key = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode()).hexdigest()
    client = redis.Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"))
    client.hset(f"key:{digest}", mapping={
        "app": args.app, "rpm": args.rpm, "budget_usd": str(args.budget_usd),
    })
    print(key)


if __name__ == "__main__":
    main()
