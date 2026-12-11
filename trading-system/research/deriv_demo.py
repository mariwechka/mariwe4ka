"""Explicit demo-only CLI. Deriv prices and settlements stay separate from OKX Paper."""
import argparse
import asyncio
import json
import os
import re
from urllib.parse import parse_qs, urlsplit

import httpx
from websockets.asyncio.client import connect

from research.fixed_lab_signals import HORIZONS_MIN

HOST = "api.derivws.com"
ROOT = "/trading/v1/options"


class DemoConnection(connect):
    def process_redirect(self, exc):
        # The authenticated OTP endpoint is pinned to one Demo URL.
        return RuntimeError("Deriv Demo transport could not establish a direct connection")


def demo_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "wss" or parts.netloc != HOST or parts.path != ROOT + "/ws/demo"
            or parts.fragment or not parse_qs(parts.query).get("otp")):
        raise ValueError("Deriv did not return the official Demo WebSocket URL")
    return url


async def receive(ws, message, kind):
    await ws.send(json.dumps(message))
    for _ in range(10):
        answer = json.loads(await asyncio.wait_for(ws.recv(), 10))
        if answer.get("error"):
            raise RuntimeError(f"Deriv rejected {kind}: {answer['error'].get('code', 'unknown')}")
        if kind in answer:
            return answer[kind]
    raise RuntimeError(f"No Deriv {kind} response")


async def inspect(args):
    account = os.environ.get("DERIV_DEMO_ACCOUNT_ID", "")
    token = os.environ.get("DERIV_DEMO_TOKEN")
    app = os.environ.get("DERIV_DEMO_APP_ID")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", account) or not token or not app:
        raise ValueError("Set DERIV_DEMO_ACCOUNT_ID, DERIV_DEMO_TOKEN and DERIV_DEMO_APP_ID locally")
    async with httpx.AsyncClient(base_url="https://" + HOST, timeout=12, follow_redirects=False) as client:
        response = await client.post(f"{ROOT}/accounts/{account}/otp",
                                     headers={"Authorization": f"Bearer {token}", "Deriv-App-ID": app})
        if response.status_code >= 300:
            raise RuntimeError(f"Deriv Demo OTP request failed with HTTP {response.status_code}")
        url = demo_url(response.json()["data"]["url"])
    try:
        async with DemoConnection(url, open_timeout=10) as ws:
            await receive(ws, {"contracts_for": args.symbol}, "contracts_for")
            proposal = await receive(ws, {"proposal": 1, "amount": args.stake, "basis": "stake",
                                     "contract_type": args.contract, "currency": args.currency,
                                     "duration": args.minutes, "duration_unit": "m", "underlying_symbol": args.symbol},
                                     "proposal")
            ask, payout = float(proposal["ask_price"]), float(proposal["payout"])
            result = {"venue": "Deriv Demo", "symbol": args.symbol, "contract": args.contract, "minutes": args.minutes,
                      "ask": ask, "payout": payout, "profit_percent": (payout / ask - 1) * 100}
            if args.execute_demo:
                if not 0 < ask <= args.stake or payout <= ask:
                    raise RuntimeError("Deriv demo quote exceeds requested stake or has invalid payout")
                buy = await receive(ws, {"buy": proposal["id"], "price": ask}, "buy")
                result["demo_contract_id"] = buy["contract_id"]
            print(json.dumps(result))
    except RuntimeError:
        raise
    except Exception:
        # Transport errors may include the OTP URL.
        raise RuntimeError("Deriv Demo transport or response failed") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", help="Official Deriv underlying symbol")
    parser.add_argument("--contract", choices=("CALL", "PUT", "CALLE", "PUTE"), required=True)
    parser.add_argument("--minutes", type=int, choices=HORIZONS_MIN, default=1)
    parser.add_argument("--stake", type=float, default=.10)
    parser.add_argument("--currency", default="USD")
    parser.add_argument("--execute-demo", action="store_true")
    values = parser.parse_args()
    if not 0 < values.stake <= 1:
        parser.error("stake must be between 0 and 1 demo units")
    asyncio.run(inspect(values))
