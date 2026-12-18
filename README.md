# Brackfast Orders

> **Read-only mirror.** This GitHub repository mirrors Brackfast Orders' own repository. Bug reports are welcome as
> issues (the template asks what is needed); pull requests are not taken (CONTRIBUTING.md). Wishes and questions go
> through the [feedback form](https://brackfast.io/#feedback). A ready-to-run zip of Brackfast Orders is no longer
> offered: its development continues as the order panel of Brackfast Charts, whose beta is on
> [brackfast.io](https://brackfast.io). About this program: [brackfast.io/orders.html](https://brackfast.io/orders.html).

**Paper accounts only.** Brackfast Orders works with paper accounts (and the Brackfast Gateway's simulated account);
connected to a live account it shows nothing of it and sends no orders.

Bracket orders clicked into a chart. Brackfast Orders never talks to a broker's API directly; it
connects to the Brackfast Gateway (`brackfast_gateway`, `../gateway`, ws://127.0.0.1:4102/), which
speaks the gateway protocol and connects to the broker:

- **Alpaca:** through Alpaca's APIs, with the keys in the gateway.
- **Interactive Brokers:** through IB Gateway (or TWS), with the gateway's Broker "Interactive Brokers". Until
  2026-12-07 Brackfast Orders had an IB connector of its own; it moved into the gateway with `ibkrio`, so every
  app sees and changes the same IB orders.

## Run

Brackfast Orders uses the Brackfast Gateway's protocol module from a folder `gateway` next to it, so clone both side
by side, into `gateway` and `orders` (there is no ready-to-run zip of Brackfast Orders any more; its order panel is in
Brackfast Charts on [brackfast.io](https://brackfast.io)):

```bash
git clone https://github.com/brackfast/brackfast-gateway.git gateway
git clone https://github.com/brackfast/brackfast-orders.git orders
cd orders
```

Python 3.13 and [uv](https://docs.astral.sh/uv/) are needed. Then:

```bash
uv sync
uv run brackfast-gateway                        # in the brackfast-gateway folder (config.cfg there)
uv run brackfast-orders
```

On Windows `.\brackfast-orders.cmd` (`.\brack` + Tab) does the same as `uv run brackfast-orders`, with the same
options (the gateway has its own `.\brackfast-gateway.cmd`).

Settings → Connection holds the gateway's host and port (4102) and "Start the Brackfast Gateway when it is not
running" (`brackfast_gateway.autostart`). Connect, or closing Settings, reconnects there. The broker, and for IB the
host, port and client id of IB Gateway / TWS, are the gateway's settings. Settings of an older Brackfast Orders with
IB Gateway as the connection are handed to the gateway's settings once (`app.hand_ib_to_gateway`), with a note in
the Log.

The settings and the log live in `%APPDATA%\Brackfast Orders`.

## Using it

| Input | What it does |
|---|---|
| SHIFT+Click | Sets an entry level (up to 4, set in Settings → Orders; when all are set, the nearest one moves). |
| CTRL+Click | Sets the stop level. |
| Esc | Clears the levels (the mouse over the chart). |

The three level actions are defaults: Settings → Hotkeys sets each to a key held (Shift, Ctrl, Alt, or a
hotkey key such as F2) plus a left or right click, a right click alone, or a key alone (acting where the
mouse is). The hints in the panel name the configured ones.
| Drag a level | Moves it. |
| Drag an order line | Replaces the order at the new price. |
| Double-click | Fits the newest bars. |

Entries above the stop make a long trade, entries below it a short one.

- **Sizing:** the risk ($) is split equally over the entries, and each bracket gets
  qty = floor(risk / n / |entry - stop|).
- **Target:** each bracket's take profit lies R × its own risk per share beyond its entry.
- **Limit:** sends one limit bracket per level.
- **Market:** sends the same number of brackets, entered now and sized from the ask (long) or
  the bid (short).
- **Add bracket:** with a position in the symbol, CTRL+Click sets the stop and Add bracket sends exits
  for the whole position: the stop and a take profit R × |average price − stop| beyond the average
  price. Whichever fills first cancels the other.

## Development

```bash
uv run pytest
```

This README is for development; users get [USER-README.md](USER-README.md) as README.txt in the archive (BUILDING.md).

## License

Brackfast Orders is source available under the Functional Source License, FSL-1.1-MIT
([LICENSE.md](LICENSE.md)): use, change and pass it on for any purpose except a competing commercial product or
service; each version becomes MIT two years after it is published. It is not "open source" in the OSI's sense. The
license does not cover the name Brackfast or its logo. The Brackfast Gateway, which Brackfast Orders connects through (with
`ibkrio`, its Interactive Brokers client), is MIT. Not affiliated with or endorsed by Alpaca or Interactive Brokers. Trading involves risk of loss; Brackfast
Orders is software, not investment advice.
