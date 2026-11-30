# Brackfast Orders

> **Read-only mirror.** This GitHub repository mirrors Brackfast Orders' own repository. Bug reports are welcome as
> issues (the template asks what is needed); pull requests are not taken (CONTRIBUTING.md). Wishes and questions go
> through the [feedback form](https://brackfast.io/#feedback). The ready-to-run program is on
> [brackfast.io](https://brackfast.io).

**Paper accounts only.** Brackfast Orders works with paper accounts (and the Brackfast Gateway's simulated account);
connected to a live account it shows nothing of it and sends no orders.

Bracket orders clicked into a chart. Brackfast Orders never talks to a broker's API directly; it
connects to a gateway:

- **Alpaca:** the Brackfast Gateway (`brackfast_gateway`, `../brackfast-gateway`). It
  speaks the gateway protocol natively, on ws://127.0.0.1:4102/.
- **Interactive Brokers:** IB Gateway (or TWS). Brackfast Orders' IB connector speaks IB's own
  protocol through ibkrio and translates it to the gateway protocol.

## Run

Brackfast Orders uses the Brackfast Gateway's protocol module from a folder next to it, so clone both side by side
(the ready program, without any of this, is on [brackfast.io](https://brackfast.io)):

```bash
git clone https://github.com/brackfast/brackfast-gateway.git
git clone https://github.com/brackfast/brackfast-orders.git
cd brackfast-orders
```

Python 3.13 and [uv](https://docs.astral.sh/uv/) are needed. Then:

```bash
uv sync
uv run brackfast-gateway                        # in the brackfast-gateway folder (config.cfg there)
uv run brackfast-orders
```

On Windows `.rackfast-orders.cmd` (`.rack` + Tab) does the same as `uv run brackfast-orders`, with the same
options (the gateway has its own `.rackfast-gateway.cmd`).

Settings → Connection chooses the gateway (Brackfast Gateway, or IB Gateway / TWS) and its host and port
(Brackfast Gateway 4102; IB Gateway 4002 / 4001, TWS 7497 / 7496), for IB also the client id.
Connect, or closing Settings, reconnects there. IB Gateway does the login itself; log in to a paper account
(shown in the top bar). Keep the client id: IB lets only the client id that placed an order change or cancel it.
Market data is requested as "delayed": live where the account has a subscription, else delayed.

- **Order ownership:** IB only lets the client that placed an order change or cancel it. Orders
  from TWS or other clients are shown, but stay read-only.
- **Live bars:** they need an API market data subscription for the symbol. Without one, the
  chart shows history, and quotes are delayed.

The settings and the log live in `%APPDATA%\Brackfast Orders`.

## Using it

| Input | What it does |
|---|---|
| SHIFT+Click | Sets an entry level (up to 4, set in Settings → Orders; when all are set, the nearest one moves). |
| CTRL+Click | Sets the stop level. |
| ALT+Click | Clears the levels. |

The three level clicks are defaults: Settings → Hotkeys sets each to a key held (Shift, Ctrl, Alt, or a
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

Brackfast Orders, `ibkrio` included, is source available under the Functional Source License, FSL-1.1-MIT
([LICENSE.md](LICENSE.md)): use, change and pass it on for any purpose except a competing commercial product or
service; each version becomes MIT two years after it is published. It is not "open source" in the OSI's sense. The
license does not cover the name Brackfast or its logo. The Brackfast Gateway, which Brackfast Orders connects through,
is MIT. Not affiliated with or endorsed by Alpaca or Interactive Brokers. Trading involves risk of loss; Brackfast
Orders is software, not investment advice.
