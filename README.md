# Kestrel Perp Drift

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/ruri08219/kestrel-perp-drift/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/ruri08219/kestrel-perp-drift/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Entry for the make.fun bounty
[predicted-perps-week-01](https://make.fun/c/predicted-perps-week-01?ref=e2sxs7f4):
a live crypto perpetuals algorithmic trading strategy racing on
predicted.gg's paper markets (`BTC-PERP.HYPERLIQUID`,
`ETH-PERP.HYPERLIQUID`, `SOL-PERP.HYPERLIQUID`) across the seven-day
window 26 Dec 2026 23:48 UTC to 2 Jan 2027 23:48 UTC, scored by
annualized MPPM at gamma = 10 over UTC daily splits.

## Strategy

Low-turnover trend-following, long or short, fully rules-based:

- **Signal:** Hyperliquid 15-minute candles, evaluated only on a fresh
  candle. Enter when the trailing 4-hour return is at least 80 bps and
  the trailing 1-hour return does not fight it by more than 30 bps;
  direction follows the 4-hour trend. Continuous flipping bleeds the
  ~10 bps/side fee plus whipsaw — turnover discipline is the edge.
- **Size:** 2% of equity notional per position, at most 2 positions,
  gross at most 4% of equity, default leverage. A liquidation (the
  -100 scoring floor) is arithmetically out of reach at this size.
- **Exits:** +120 bps take profit, -90 bps stop, 8-hour time stop,
  2-hour per-symbol cooldown, early exit when hourly funding runs
  against the position by more than 2 bps/hour, and a full flatten one
  hour before the deadline.
- **Participation sleeve:** fewer than 12 fills by 31 Dec 00:00 UTC
  drops the entry threshold to 40 bps at 1.5% notional until 14 fills
  (25 bps from 1 Jan), so a quiet tape cannot strand the entry under
  the 10-fill gate.
- **Risk:** no new entries once equity is -1% from the UTC day start;
  crypto perpetuals only — a spot fill would be out of class.
- **Execution:** every race order is tagged `mf1.<commit8>.<n>`; clips
  that hit the venue volume cap are halved and retried (up to three
  halvings). Nothing trades until the bot is armed with the submitted
  commit.

MPPM(gamma = 10) punishes variance hard, so the bot trades for a smooth
equity curve: small positions, wide-enough targets to clear fees, and
cash whenever the trend is not clearly paying for the round trip.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` byte-identical (stdlib only).
- `bot.py` — the live strategy; runs on the entrant's own infrastructure
  against `https://api.predicted.gg` with `CT_API_KEY` in the
  environment (never committed).
- `PREDICTED.json` — bind-by-receipt tying the predicted.gg agent to
  this entry.

## License

MIT — see [LICENSE](LICENSE).
