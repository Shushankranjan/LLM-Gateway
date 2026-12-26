"""Integer micro-dollar accounting; JSON is used as a dependency-free YAML subset."""
import json
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODELS = json.loads((ROOT.parent / "config/models.yaml").read_text())
RESERVE = (ROOT / "lua/reserve.lua").read_text()
SETTLE = (ROOT / "lua/settle.lua").read_text()


def budget_micros(value):
    amount = Decimal(value)
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Invalid budget")
    return int((amount * 1_000_000).to_integral_value(rounding=ROUND_FLOOR))


def cost(model, provider, input_tokens, output_tokens):
    prices = MODELS[model][provider]
    amount = (input_tokens * Decimal(prices["input_usd_per_million"])
              + output_tokens * Decimal(prices["output_usd_per_million"]))
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def estimate(body):
    tokens = sum(len(message.content.encode("utf-8")) + 10 for message in body.messages)
    return max(cost(body.model, provider, tokens, body.max_tokens)
               for provider in MODELS[body.model])


def actual_cost(body, result, provider="primary"):
    usage = result.get("usage") if isinstance(result, dict) else None
    if not isinstance(usage, dict):
        return None
    counts = [usage.get("prompt_tokens"), usage.get("completion_tokens")]
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    return cost(body.model, provider, *counts)


async def reserve(client, name, amount, limit):
    return bool(await client.eval(RESERVE, 1, name, amount, limit))


async def settle(client, name, reserved, actual):
    await client.eval(SETTLE, 1, name, actual - reserved)
