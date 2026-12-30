"""Integer micro-dollar accounting; JSON is used as a dependency-free YAML subset."""
import json
import os
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path

ROOT = Path(__file__).resolve().parent
def load_models():
    source = os.getenv("MODELS_JSON") or (ROOT.parent / "config/models.yaml").read_text()
    try:
        models = json.loads(source)
        if set(models) != {"default"} or set(models["default"]) != {"primary", "backup"}:
            raise ValueError
        for provider in models["default"].values():
            if not isinstance(provider["model"], str) or not provider["model"].strip():
                raise ValueError
            for field in ("input_usd_per_million", "output_usd_per_million"):
                price = Decimal(provider[field])
                if not price.is_finite() or price < 0:
                    raise ValueError
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise ValueError("Invalid model configuration") from None
    return models


MODELS = load_models()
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
