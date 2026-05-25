import os, sys
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from trading.trader import Trader
from trading.models import Wallet
import asyncio


async def main():
    master = Wallet(name="MASTER", token="")
    slaves = [
        Wallet(name="S1", token="", proxy=None, qty_scale=1.0, leverage=20),
    #    Wallet(name="S2", token="WEBb521d5733ed19f47275d9a49a43382011860456db4614b2a90040a9b631b39c7", proxy=None, qty_scale=1.0, leverage=20),
    ]

    t = Trader(master, slaves)

    # внешние подписки (это потом заберет бэкендер и будет писать в БД)
    t.on_order(lambda ev: print("ORDER:", ev.type, ev.wallet.name, ev.snapshot.symbol, ev.snapshot.order_id))
    t.on_fill(lambda f: print("FILL:", f.wallet.name, f.symbol, f.qty, f.price))
    t.on_close(lambda c: print("CLOSE:", c.wallet.name, c.symbol, c.realized_pnl, "fees:", c.fees))

    await t.open_socket()

    try:
        while True:
            await asyncio.sleep(1)
    finally:
        await t.stop_all_trades()

if __name__ == "__main__":
    asyncio.run(main())