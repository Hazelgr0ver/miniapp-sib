import os
import sys
import asyncio

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from trading.trader import Trader
from trading.models import Wallet


async def main():


    master = Wallet(
        name="MASTER",
        token=os.getenv(
            "MASTER_TOKEN",
            "WEB319cd20174416c4ab3d9f312899afc6d2bb7143e9a09f0ddd632fd4e5e163765",
        ),
    )

    slaves = [
        Wallet(
            name="S1",
            token=os.getenv(
                "SLAVE1_TOKEN",
                "WEBbca3a265e00b3ac8822cd23ba8ae32ee5b812e7624e9fd8fd9ace800e915658b",
            ),
            proxy=None,

            # старый режим масштабирования можно оставить как fallback
            qty_scale=1.0,

            # новые параметры для слейва
            leverage=20,              # плечо
            entry_amount_usdt=6.0,  # фиксированная сумма входа
            delay_sec=5.0,           # задержка копирования в секундах
            tp_percent=5.0,
            sl_percent=2.5,      # TP/SL = 5% от цены входа
            copy_tp_sl_from_master=False,
        ),

        # Пример второго слейва
        # Wallet(
        #     name="S2",
        #     token=os.getenv(
        #         "SLAVE2_TOKEN",
        #         "WEBb521d5733ed19f47275d9a49a43382011860456db4614b2a90040a9b631b39c7",
        #     ),
        #     proxy=None,
        #     qty_scale=1.0,
        #     leverage=10,
        #     entry_amount_usdt=25.0,
        #     delay_sec=2.0,
        #     tpsl_percent=3.0,
        #     copy_tp_sl_from_master=False,
        # ),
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