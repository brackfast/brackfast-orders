Brackfast Orders places bracket orders by clicking into a chart: an entry, a stop loss and a take profit,
sized from the dollars you want to risk. It does not talk to your broker directly but through the
Brackfast Gateway (formerly the Alpaca Gateway), running on your computer. It is in this folder too
(brackfast_gateway/), and Brackfast Orders starts it by itself. The gateway connects to

- Alpaca, with your Alpaca API key, or
- Interactive Brokers, through IB Gateway or TWS from Interactive Brokers.

Nothing needs to be installed: everything Brackfast Orders needs is in this folder.

Formerly Brackfast: at its first start Brackfast Orders takes over Brackfast's settings,
license and window layout. A shortcut or taskbar pin of brackfast.exe still starts the old
program: make a new one for brackfast-orders.cmd.


STARTING BRACKFAST
------------------

1. Start Brackfast Orders:
   - Windows: double-click brackfast-orders.cmd. The first time, Windows asks whether to run it
     ("The publisher could not be verified"): the file is a short script, and Windows cannot sign
     scripts. Open it in Notepad to see what it starts, then click Run; untick "Always ask" to not
     be asked again.
   - Linux: run ./brackfast-orders in this folder.
2. When no Brackfast Gateway runs on this computer, Brackfast Orders starts the one in this folder.
   The first time its window asks for your Alpaca API key (or fill it into config.cfg, see the
   gateway's guide brackfast_gateway/README.txt; the gateway that comes with Brackfast Orders keeps
   it in %APPDATA%\brackfastgw\config.cfg). Started so, the gateway's window opens minimized when
   it has the key, and the gateway ends by itself once Brackfast Orders has closed and no other
   program (Brackfast Charts) uses it. A gateway you started yourself (brackfast-gateway.cmd) is used
   as it is and never stopped by Brackfast Orders.

By default Brackfast Orders connects to the Brackfast Gateway's paper account on this computer. To connect
elsewhere, open Settings (the gear in the title bar), Connection:

- Host: the computer the Brackfast Gateway runs on; 127.0.0.1 is this computer.
- Port: the gateway's port, 4102.
- Start the Brackfast Gateway when it is not running (on by default; this computer only).

Click Connect, or close Settings: Brackfast Orders connects there and remembers it.

The end of the top bar shows the account, PAPER in blue or LIVE in orange, and a light for the
connection to the gateway (green: ready, amber: starting, red: not connected); hover them for
details. Brackfast Orders reconnects by itself.


INTERACTIVE BROKERS
-------------------

- Choose it in the Brackfast Gateway: its settings (the gear in the gateway's window), tab Gateway,
  Broker "Interactive Brokers", with IB Gateway's host, port (IB Gateway 4002 paper, 4001 live; TWS
  7497 paper, 7496 live) and the client id. Restart the gateway. See brackfast_gateway/README.txt.
- IB Gateway or TWS does the login and decides paper or live; no password goes into Brackfast. Enable
  the API in IB Gateway / TWS: Configure, Settings, API.
- Keep the gateway's client id: IB lets only the client that placed an order change or cancel it.
  All Brackfast programs go through the gateway and share its id. Orders from TWS or other programs
  are shown but stay read-only.
- Brackfast Orders connected to IB Gateway itself before (Settings, Connection). Its host, port and
  client id are handed to the gateway's settings at the first start of this version, and a note in
  the Log says so; choose the Broker there.
- Live bars and quotes need an API market data subscription for the symbol at IB. Without one,
  the chart shows history and quotes are 15 minutes delayed.


THE CHART
---------

Type a symbol (SPY) or a timeframe (5m, 1h, 1d) anywhere in the window and press Enter.

    SHIFT+Click          set an entry level (up to 4; with all set, the nearest one moves)
    CTRL+Click           set the stop level
    ALT+Click            clear the levels
    drag a level         move it
    drag an order line   change the order's price at the broker
    x on a label         cancel the order, or close the position
    double-click         show the newest bars
    EXT / REG            (right of the time labels) switch extended / regular trading hours
    mouse wheel          zoom the time axis (CTRL+wheel: around the mouse)
    wheel / drag on the price axis   scale the prices; double-click it to scale them automatically

Entries above the stop make a long trade, entries below it a short one. All entries go on one side
of the current price: below it for pullbacks (limit orders) or above it for breakouts (stop orders),
not both in one trade (the Limit buttons stay off and say why). Breakout entries need "Enable stop
limit orders for entries beyond the price" (Settings, Orders, on by default); without it an entry
beyond the price makes no orders, since a limit order there would fill at once. The level clicks can
be changed in Settings, Hotkeys.

An order line dropped through the current price (a sell limit below the bid, a buy limit above the
ask, a stop the price has already passed) would fill or trigger at once: Brackfast Orders asks first.
Settings, Orders: "Warn when a dragged order would fill or trigger at once" (on by default).


PLACING ORDERS
--------------

The panel next to the chart:

- Risk per Trade $: what you lose if the stop is hit, split equally over the entries. Each bracket
  gets the number of shares that risks its part.
- Target Reward/Risk (R): the take profit lies R times the risk per share beyond each entry.
- Stop Limit Offset: entries beyond the current price (breakouts) go in as stop limit orders this
  far beyond the stop price, in dollars (0.05) or as a share of the risk per share (10%).
  0: plain stop orders.
- Limit Buy / Limit Sell [1] [2] [3] ... (as many buttons as "Entry levels (at most)" in Settings):
  with one entry level, [2] and [3] split its shares into that many brackets at the same entry,
  stop and take profit, so one line is enough for several orders. With several entry levels, one
  bracket per level at its price: only the button with their number works. (Levels beyond the
  current price read Stop or Stop Limit instead of Limit.)
- Market Buy / Market Sell [1] [2] [3] ...: with only a stop loss clicked (no entry levels), entered now
  at the market: a buy when the price is above the stop, a sell when below. The shares risk the Risk
  per Trade from the current price (the ask for a buy, the bid for a sell) to the stop, the take
  profit R times that distance beyond it; [2], [3] ... split them into that many brackets with the
  same stop and take profit. With an entry level set, the market buttons are disabled.
- Clear Levels: removes the planned levels.
- With a position: Cancel Orders, Close Position (at market), and Add bracket, which sends a stop
  loss and a take profit for the whole position, one cancelling the other.
- Split Bracket [2] [3] ...: when one bracket protects the whole position, it can be split into that
  many brackets with the same stop and take profit, the shares divided between them. The bracket is
  cancelled first and the new ones are sent as soon as it is gone (a fraction of a second without
  exits); if an exit fills meanwhile, nothing new is sent.
- Cancel Partial % TP (a field under Time in Force; 0 = off): when a bracket's entry is only
  partly filled and the price then moves this far toward the target (a percentage of the way from the
  entry to the target), the rest of the entry is cancelled and the shares filled get exits of their
  own: a take profit and a stop loss at the bracket's prices, for exactly those shares. With Interactive
  Brokers, the bracket's take profit and stop loss already follow the shares filled and stay when the
  rest is cancelled: they are kept, and no new ones are sent. Each working
  bracket shows its level as a dotted line on the chart, joined to its take profit; drag it to move
  that bracket's level (dropped where the price already is, with the entry partly filled, it asks
  first: it would act at once), or click the x on its tag to switch Cancel Partial off for that bracket
  (Enter in the field brings removed lines back). A bracket keeps the percentage it got: a new value
  in the field is for brackets that have none yet. When the take profit moves, the level moves along
  with it at that percentage (a move that takes it to where the price already is, with the entry
  partly filled, asks first). Settings, Orders, "Show Partial Level Tags" off hides only the tags;
  the lines and their links stay. It works while Brackfast Orders runs (also for symbols the chart
  does not show at the moment).
- Flatten Account (red): cancels every working order of the account and closes every
  position at market, for all symbols (it always asks first).

Below the chart: Positions, Orders and the Log.

The top bar shows the account's profit or loss today (Day, green or red): its equity against the
previous close, open positions included. It can be hidden (Settings, Orders); with the daily loss
limit reached it is shown anyway. A position's open profit or loss (in the panel, the Positions tab
and on the chart's position line) can be hidden there too. With a daily loss limit set (Settings, Orders), reaching it blocks new
positions for the rest of the New York day, even if the loss gets smaller again; cancelling,
changing and closing orders and positions, and Add bracket, still work. Deposits and withdrawals
during the day count as profit or loss there.


SETTINGS
--------

Click the gear in the title bar. Changes apply at once and are saved when the dialog closes.
Defaults resets the current tab.

- Connection: the gateway, its host and port (see Starting Brackfast Orders).
- Chart: colors, watermark, OHLCV of the hovered candle, extended or regular trading hours and
  whether the chart shows them (EXT / REG), the pre- and post-market highlight, the volume pane.
- Lines: each line's color, style and width: planned levels, orders, the position, bid and ask.
- Orders: confirmations for cancelling and closing with the x, the highest Risk per Trade $ the panel
  accepts, the daily loss limit (0: off), today's profit / loss in the top bar, a position's open profit / loss, stop orders for entries beyond the price, the most entry levels, linking a bracket's
  lines.
- Hotkeys: the level clicks, reload (F5) and fullscreen (F11).
- About: the version, updates (Check for updates; by default Brackfast Orders checks at every start), and the
  software Brackfast Orders uses with its licenses.

Settings and the log are stored in:

    Windows:  %APPDATA%\Brackfast Orders
    Linux:    ~/.config/Brackfast Orders


PAPER ACCOUNTS ONLY
-------------------

Brackfast Orders works with paper accounts and the Brackfast Gateway's simulated account, free.
Connected to a live account, it shows nothing of it and sends no orders. Live trading comes with a
later version.


LICENSE
-------

Brackfast Orders' source is public under the Functional Source License (FSL-1.1-MIT): you may use,
change and pass it on for any purpose except a competing commercial product; each version becomes
MIT two years after it is published. The name Brackfast and its logo are not part of the license.


UPDATES
-------

At start, Brackfast Orders asks the website which version is the newest; only that request is sent, nothing
about you or your account. When there is a newer one, a blue note at the top right of the chart says
so; its x hides it.

Click the note (or Settings, About: Update and restart): Brackfast Orders downloads the new version and
checks it (it installs only versions signed by us). Then the note says "Restart now": Brackfast Orders
closes and starts again as the new version, in a few seconds. Orders and positions stay at the
broker, your settings stay as they are, and the previous version is kept next to the program
folder (<folder>.old). Where Brackfast Orders can not replace itself (a folder you may not write to), the
note opens the download page instead.

Settings, About: Check for updates, and the check at start on or off.


IF SOMETHING GOES WRONG
-----------------------

The log is brackfast-orders.log in the settings folder above.

Windows: Brackfast Orders has no console window. If it does not open at all, open a command prompt in
its folder, start python\python.exe -m brackfast_orders there, and send what it prints along with any
question. Linux: start it in a terminal and send what it prints.

If Windows blocks the program: right-click the zip, Properties, Unblock, before unpacking.


REMOVING IT
-----------

Delete this folder, and the settings folder listed under Settings.


LICENSES
--------

Third-party software in Brackfast Orders and its licenses: THIRD-PARTY-LICENSES.txt, or Settings, About.
