# Changes

What each version brings, for users. The build writes the section of the version it builds to
`dist/brackfast-orders-<version>-changes.md`, next to the archive (for the website). Add a section `## X.Y.Z`
before tagging `vX.Y.Z`; the newest comes first.

## Next

- **The Brackfast Gateway comes along**: the download has the Brackfast Gateway in it (brackfast_gateway/, MIT,
  LICENSES.txt says which part is under which license), and Brackfast Orders starts it when none runs on this
  computer: no second program to download and start. Its window opens minimized once it has your Alpaca key (the
  first time it asks for it, or fill it into %APPDATA%\brackfastgw\config.cfg). It ends by itself once Brackfast
  Orders has closed and no other program uses it; a gateway you started yourself is never stopped. Settings,
  Connection: "Start the Brackfast Gateway when it is not running" (on).
- **Interactive Brokers through the Brackfast Gateway**: Brackfast Orders no longer connects to IB Gateway / TWS
  itself; the Brackfast Gateway does (its settings, Broker "Interactive Brokers"), so Brackfast Orders and Brackfast
  Charts see and change the same IB orders. Settings, Connection is the gateway's host and port only. If Brackfast
  Orders was set to IB Gateway, its host, port and client id go to the gateway's settings at the first start, and
  the Log says what to choose there.

- **Cancel Partial with Interactive Brokers**: IB keeps a bracket's take profit and stop loss for the shares
  filled when the rest of the entry is cancelled. Brackfast Orders now leaves them as they are, instead of
  cancelling them and sending new ones: the shares no longer go without a stop for a moment, and there is never a
  second stop loss for the same shares.

## 0.6.2

- **Linux: the window fills its frame.** 0.6.1 could sit smaller and off-center inside a black system window, where
  it could not be moved, when an earlier version had left its window's place behind. It now always fills the window.

## 0.6.1

- **Linux: the mouse and the chart agree again.** On Linux Brackfast Orders now opens an ordinary window with the
  system's frame (move, maximize and close it there; the gear stays in Brackfast's bar). Its own frameless window,
  as on Windows, needs to know where it is on the screen, and Wayland desktops (GNOME, WSL) do not say: the
  crosshair sat about a title bar's height away from the mouse. Windows is unchanged.

## 0.6.0

- **The source code, ready to run:** Brackfast Orders now comes as its source code with its own Python, the same code
  that is public on GitHub (source available under the FSL). Start it with `brackfast-orders.cmd` (Windows) or
  `./brackfast-orders` (Linux). Coming from 0.5.0 or older: download this version once by hand; "Update and restart"
  of those versions can not install it.
- **Paper accounts only, in every version:** connected to a live account, Brackfast Orders shows nothing of it and
  sends no orders. The license key for live trading (Settings, License) is gone.
- **A bracket's orders stay in order:** while a bracket's entry still works, its entry can't be dragged past
  its stop loss or take profit, nor a leg past the entry (the broker refused such a move, and the line stayed where
  it was dropped). A move the broker refuses now puts the line back at once.
- **Grabbing a tag moves its own line:** where a line runs behind another line's tag, a drag that starts on the
  tag moves the tag's line, not the one behind it, and the whole tag can be grabbed.
- **Cancel Partial:** a new field in the Bracket frame, "Cancel Partial % TP". When a bracket's entry is
  only partly filled and the price moves that far toward the target, the rest of the entry is cancelled and the
  shares filled get their own take profit and stop loss at the bracket's prices. Each bracket's level is a dotted
  line on the chart, joined to its take profit, that can be dragged (into the price, with the entry partly filled, it
  asks first); its x switches it off for that bracket (Enter in
  the field brings removed lines back; Settings, Orders, "Show Partial Level Tags" hides only the tags). A bracket
  keeps its percentage: a new one is for brackets that have none yet; a moved take profit takes the level along.
  Off until a percentage is set.
- **A list of symbols while you type one:** the symbol field and the box that opens when you type over the chart
  show the market's symbols matching what you typed, with their names (as in Brackfast Charts); Up / Down and
  Enter or a click take one. With IB (IB's own search: the list comes a moment after you stop typing, US stocks
  and ETFs) and with the Brackfast Gateway (0.6 or newer).
- **IB: no more "Duplicate order id"** after restarting Brackfast Orders the same day: IB sometimes hands out an
  order number it has seen before; the order is now placed again with a new number, without an error.
- **Typing over the chart works right after the start:** the first time, the symbol box opened unseen and took
  the keys.
- **Orders show their id at the broker** (IB's permanent id, Alpaca's order id; hover it for Brackfast Orders' own)
  in the Orders tab's last column, always whole: the columns are as wide as their text
  at least, and a narrow window scrolls the table sideways.
- **Plainer tables:** the Positions and Orders tabs and Settings → Lines have lines between the rows, no more
  alternating row shades.

## 0.5.0

- **New name: Brackfast Orders** (formerly Brackfast), next to the Brackfast Gateway and Brackfast Charts. The
  program is brackfast-orders.exe in the folder brackfast-orders (the beta: brackfast-orders-beta). At its first
  start it takes over Brackfast's settings, license and window layout. A shortcut or taskbar pin of brackfast.exe
  still starts the old program: make a new one.
- **The Alpaca Gateway is now the Brackfast Gateway:** the same program under a new name (it also offers
  Yahoo Finance's prices with a simulated account). Settings → Connection shows the new name; your
  settings stay as they are.
- **Flat buttons, cleaner edges:** the panel's buttons have no outline any more, and no control has the shadow
  line under its outline (it made the edges look doubled); corners are 2 px everywhere, and fields and
  buttons are a little taller (20 px), easier to read and to hit. The Positions / Orders / Log tabs and
  Settings' tabs sit inside their frame; the selected tab is lighter.
- **Windows stay apart:** a dialog can no longer be docked into another window as a tab by dragging it.
- **Settings stays open after picking a color** (a click back into the dialog closed it).

## 0.4.0

- **Several orders from one entry line:** the Limit button is now Limit Buy [1] [2] [3] ... (as many as
  "Entry levels (at most)" in Settings). With a stop and a single entry line, [2] or [3] places that
  many brackets at the same entry, stop and take profit, the shares split between them. With several
  entry lines only the button with their number works (one bracket per line, as before). The market
  buttons for a stop alone go up to the same number.
- **Market only from a stop alone:** with an entry line set, the market buttons are disabled (before,
  Market entered the lines' brackets at the current price). Clear the entry lines to enter at market.
- **Split Bracket:** when a single bracket protects your whole position, the panel offers Split Bracket
  [2] [3] ...: the same stop and take profit as that many brackets, the shares divided between them
  (for example to take part of the position off at a different price later).
- **Confirmations:** the Send and Cancel buttons are centered; Flatten Account's question is on two
  lines.
- **Entries on one side of the price:** entry lines both above and below the current price (a breakout and
  a pullback in one trade) no longer make orders; the Limit buttons stay off and the line under them
  says why.
- **Breakout entries only as stop orders:** with "Enable stop limit orders for entries beyond the price"
  off (the setting's new name, before "Use stop orders for entries beyond the price"), an entry line
  beyond the current price (above it for a long) no longer sends a limit order that would fill at once;
  the Limit buttons stay off and say why.
- **Warning before an order fills by mistake:** dragging an order line through the current price (a take
  profit below the bid, a stop the price has passed) now asks first, since the order would fill or
  trigger at once. Settings, Orders: "Warn when a dragged order would fill or trigger at once" (on by
  default).

## 0.3.3

- **Dragging a level past the chart:** an entry, a stop or an order line dragged above or below the bars in view no
  longer runs away from the mouse; the price axis holds still while the line is held and fits again after.

## 0.3.2

- **Hide a position's open profit / loss:** Settings, Orders, "Show a position's open profit / loss".
  Off, the panel, the Positions tab and the chart's position line show no P&L (today's P&L in the top
  bar has its own switch next to it).

## 0.3.1

- **Market entry from a stop alone:** click only a stop loss into the chart and the panel offers
  Market Buy (price above the stop) or Market Sell (below it), as one bracket or split into 2 or 3.
  The size comes from your risk and the distance from the current price to the stop, the take profit
  from Target Reward/Risk; the chart shows the target line. No entry level needed any more.
- **Cancel Orders:** with 10 or more working orders the button reads "Cancel (12)" so the count stays
  readable (before, it was cut off).
- **Flatten Account:** the Close All button is now called Flatten Account and is red: it cancels
  every order and closes every position of the whole account, not only the chart's symbol.
- **The stock's name in the chart:** below the symbol and timeframe watermark, in smaller letters (from
  the gateway: the Alpaca Gateway from 0.3.1 on, and Interactive Brokers).

## 0.3.0

- **Update and restart:** when a newer version is out, click the note in the chart (or Settings, About):
  Brackfast downloads it, checks that it is signed by us, and restarts into it. Orders and positions
  stay at the broker, your settings stay, the previous version is kept next to the program folder.
- **Settings across versions:** a setting a version can not read now costs only that setting (before,
  all of them were reset); settings of a newer version survive going back to an older one.

## 0.2.0

- **Free beta for paper accounts:** Brackfast Beta trades paper accounts only and needs no license key.
- **Daily loss limit:** set in Settings, Orders; once the account has lost that much today, no new
  positions until the next New York day (exits always work). The top bar shows today's profit or loss.
- **Close All:** one button cancels every order and closes every position of the account.
- **Live bars:** the broker's own bar of a minute (and its corrections) now replaces what the chart drew
  while the minute was forming, also when it arrives after the next minute has begun. Before, wicks
  from odd trades stayed until a reload.
- **Interactive Brokers:** closing all positions now waits until IB has confirmed the cancels (before,
  IB could reject the closes).
- **Trader Workstation:** Brackfast now works with TWS as well as IB Gateway; quotes come live where you
  have the market data, delayed otherwise.
- **Connection in Settings:** gateway, host, port and IB client id are set in Settings, Connection; no
  configuration file any more.
- **Regular or extended hours:** the EXT / REG badge in the chart's corner switches between them.
- **Paper or live at a glance:** the top bar shows the account as PAPER (blue) or LIVE (orange).
- **Check for updates:** at start and in Settings, About; a newer version shows as a note in the chart.
- **About in Settings:** the version, the update check and the licenses of the software Brackfast ships
  with (THIRD-PARTY-LICENSES.txt).
- **Chart:** the price and volume ranges fit the bars in view, and the OHLC line follows the mouse over
  the volume pane too. When the gateway disconnects, the chart clears instead of showing old bars.
- **Two live Brackfasts:** a license now trades live on two computers at once.
- **A bolder icon:** easier to see in the title bar and the taskbar.

## 0.1.0

The first release.

- **Bracket orders from the chart:** SHIFT+Click sets up to four entry levels, CTRL+Click the stop;
  each entry becomes a bracket with its own take profit, sized from the dollars you risk.
- **Limit or market:** Limit sends the brackets at their levels, Market enters them now. Entries
  beyond the price go in as stop or stop limit orders (breakouts).
- **Managing a trade:** drag an order line to change its price, cancel or close with the x on its
  label, and Add bracket puts a stop loss and a take profit on an open position.
- **Alpaca and Interactive Brokers:** through the Alpaca Gateway, or IB Gateway / TWS.
- **Chart:** candles from 1 minute to daily with live bars, bid and ask, volume, pre- and
  post-market highlighted; colors and lines set in Settings.
- **Hotkeys:** the level clicks, reload and fullscreen can be changed.
- **Paper free, live with a license:** one Brackfast trades live at a time; open positions can
  always be managed.
- **Windows:** one folder that runs as it is, nothing to install.
