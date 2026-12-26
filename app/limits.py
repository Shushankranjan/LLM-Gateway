from pathlib import Path

RATE = (Path(__file__).resolve().parent / "lua/rate.lua").read_text()


async def allow(client, app, rpm, now):
    return bool(await client.eval(RATE, 1, f"rate:{app}:{int(now.timestamp()) // 60}", rpm))
