"""Kestrel Perp Drift — live crypto perpetuals bot for predicted-perps-week-01.

Race shape (make.fun predicted-perps-week-01, predicted.gg paper perps,
2026-12-26T23:48Z to 2027-01-02T23:48Z, scored by MPPM gamma=10 over UTC
daily splits, >=10 perp fills, >=80% orders tagged mf1.<commit8>.<n>,
liquidation = -100 floor):

  * Universe: BTC-PERP.HYPERLIQUID, ETH-PERP.HYPERLIQUID,
    SOL-PERP.HYPERLIQUID (asset_class "crypto"). Nothing else is ever
    ordered: a spot fill would be out of class and zero the entry.
  * Signal: low-turnover trend-following on Hyperliquid 15-minute
    candles, evaluated only when a new 15-minute candle starts. Enter
    only when the trailing 4-hour return is at least 80 bps and the
    trailing 1-hour return does not fight it by more than 30 bps;
    direction follows the 4-hour trend (long or short). The earlier
    crypto race showed continuous EMA-cross / hourly flipping bleeding
    ~10 bps per side in fees plus whipsaw; turnover discipline is the
    edge, and gamma=10 punishes variance harder than it rewards drift.
  * Size: 2% of equity notional per position, at most 2 positions,
    gross at most 4% of equity, default (1x) leverage. At that size a
    liquidation is arithmetically out of reach and the daily-split
    variance stays tiny.
  * Exits: take profit +120 bps, stop -90 bps from entry mark, 8-hour
    time stop, 2-hour per-symbol cooldown after any exit, early exit
    when hourly funding runs against the position by >2 bps/hour
    (Hyperliquid asset contexts), full flatten one hour before the
    deadline so no position crosses the final split.
  * Participation sleeve: if fewer than 12 fills by 31 Dec 00:00Z the
    entry threshold drops to 40 bps at 1.5% notional until 14 fills,
    and to 25 bps from 1 Jan, so a quiet tape cannot strand the entry
    under the 10-fill hard gate. Round trips stay small either way.
  * Daily halt: no new entries once equity is -1% from the UTC day
    start; exits always continue.

Mechanics:
  * Prices/signals from the Hyperliquid public info API
    (candleSnapshot); predicted.gg serves no perp quotes in its
    instrument list. If the feed fails, no new entries are opened.
  * Every race order is a market order tagged client_order_id
    mf1.<commit8>.<n> with a persistent monotonic counter. Entries use
    a notional string (2 decimals); exits use the exact position qty.
    A volume-cap rejection halves the clip, up to three halvings.
  * The commit8 and armed flag are read from a JSON config outside the
    repo every cycle; nothing is ordered until armed with the
    submitted commit, so the tag always names the final entry.
  * No API key in the repository: CT_API_KEY comes from the process
    environment of the machine running the bot.

Environment:
  CT_API_KEY    predicted.gg agent API key (required, never committed)
  RACE_CONFIG   path to {"commit8": "........", "armed": true} JSON
  BOT_STATE_DIR directory for persistent state JSON
  POLL_SEC      seconds between cycles (default 60)
  DRY_RUN       "1" logs intended orders without placing them
  ONCE          "1" runs a single cycle and exits
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from typing import Any

API = os.environ.get("CT_API_URL", "https://api.predicted.gg").rstrip("/")
HL_API = "https://api.hyperliquid.xyz/info"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

COINS = ["BTC", "ETH", "SOL"]
SYMBOL = {coin: f"{coin}-PERP.HYPERLIQUID" for coin in COINS}
RACE_END = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
FLATTEN_AT = RACE_END - timedelta(hours=1)
PARTICIPATION_AT = datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)
LATE_PARTICIPATION_AT = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)

ENTRY_RET4H_BPS = 80.0
PARTICIPATION_RET4H_BPS = 40.0
LATE_RET4H_BPS = 25.0
MAX_COUNTER_RET1H_BPS = 30.0
NOTIONAL_FRAC = 0.02
PARTICIPATION_NOTIONAL_FRAC = 0.015
MAX_POSITIONS = 2
GROSS_FRAC = 0.04
TAKE_PROFIT_BPS = 120.0
STOP_LOSS_BPS = -90.0
MAX_HOLD_HOURS = 8.0
COOLDOWN_HOURS = 2.0
FUNDING_EXIT_BPS_PER_HOUR = 2.0
DAILY_HALT_RET = -0.01


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def http_json(url: str, api_key: str | None = None,
              payload: dict | None = None) -> Any:
    """JSON call with backoff on 429/503 and transient network errors.

    Retrying an order post is safe: it carries the same client_order_id
    idempotency key. Other HTTP errors raise immediately.
    """
    headers = {"Accept": "application/json", "User-Agent": UA}
    data = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    last_error: Exception | None = None
    for attempt in range(4):
        request = urllib.request.Request(
            url, data=data, headers=headers,
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (429, 503) and attempt < 3:
                wait = 3 * (attempt + 1)
                log(f"HTTP {exc.code} {url}; backing off {wait}s")
                time.sleep(wait)
                last_error = RuntimeError(f"HTTP {exc.code}: {body[:200]}")
                continue
            raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc
        except Exception as exc:  # transient network error: retry
            last_error = exc
            if attempt < 3:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url} failed after retries: {last_error}")


def candle_view(coin: str) -> dict[str, float] | None:
    """Latest Hyperliquid 15m close plus trailing 4h/1h returns in bps."""
    now_ms = int(time.time() * 1000)
    payload = {"type": "candleSnapshot",
               "req": {"coin": coin, "interval": "15m",
                       "startTime": now_ms - 6 * 3600 * 1000,
                       "endTime": now_ms}}
    try:
        rows = http_json(HL_API, payload=payload)
        closes = [float(row["c"]) for row in rows]
    except Exception as exc:
        log(f"feed {coin} failed: {exc}")
        return None
    if len(closes) < 18:
        log(f"feed {coin}: only {len(closes)} candles")
        return None
    price = closes[-1]
    return {
        "price": price,
        "ret4h_bps": (price / closes[-17] - 1.0) * 10000.0,
        "ret1h_bps": (price / closes[-5] - 1.0) * 10000.0,
    }


def funding_rates() -> dict[str, float]:
    """Hourly funding per coin from Hyperliquid asset contexts (decimal)."""
    try:
        doc = http_json(HL_API, payload={"type": "metaAndAssetCtxs"})
        universe = doc[0]["universe"]
        contexts = doc[1]
        out = {}
        for meta, ctx in zip(universe, contexts):
            if meta.get("name") in COINS and ctx.get("funding") is not None:
                out[meta["name"]] = float(ctx["funding"])
        return out
    except Exception as exc:
        log(f"funding fetch failed (ignored): {exc}")
        return {}


class Bot:
    def __init__(self) -> None:
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        if not self.api_key:
            raise RuntimeError("CT_API_KEY is not set")
        self.config_path = Path(os.environ.get("RACE_CONFIG", "race-config.json"))
        state_dir = Path(os.environ.get(
            "BOT_STATE_DIR", Path(__file__).resolve().parent))
        state_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = state_dir / "bot-state.json"
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.state = self.load_state()
        self.funding: dict[str, float] = {}
        self.funding_at = 0.0

    def load_state(self) -> dict[str, Any]:
        if self.state_path.is_file():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception as exc:
                log(f"state unreadable ({exc}); starting fresh")
        return {"counter": 0, "fills": 0, "entries": {}, "cooldowns": {},
                "day": None, "day_start_equity": None, "last_eval_bucket": None}

    def save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def config(self) -> dict[str, Any]:
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def next_tag(self, commit8: str) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        self.save_state()
        return f"mf1.{commit8}.{self.state['counter']}"

    def place(self, commit8: str, coin: str, side: str,
              notional: float | None = None, qty: float | None = None,
              qty_text: str | None = None) -> bool:
        """Tagged market order; halve the clip on volume-cap rejects (x3).

        Exits pass qty_text, the position's own qty string, so a close
        sends the venue's exact figure instead of a float reformat that
        could leave dust (or overshoot into a flip) on 8-decimal sizes.
        """
        clip_notional, clip_qty = notional, qty
        for slicing in range(4):
            body: dict[str, Any] = {
                "client_order_id": self.next_tag(commit8),
                "symbol": SYMBOL[coin],
                "asset_class": "crypto",
                "side": side,
                "type": "market",
                "time_in_force": "gtc",
            }
            if clip_notional is not None:
                body["notional"] = f"{clip_notional:.2f}"
                size_text = f"${clip_notional:,.2f}"
            elif qty_text is not None and slicing == 0:
                body["qty"] = qty_text.lstrip("-")
                size_text = f"qty {body['qty']}"
            else:
                body["qty"] = f"{abs(clip_qty):.8f}"
                size_text = f"qty {abs(clip_qty):.8f}"
            if self.dry_run:
                log(f"DRY {side} {size_text} {SYMBOL[coin]} id={body['client_order_id']}")
                self.state["fills"] = int(self.state.get("fills", 0)) + 1
                self.save_state()
                return True
            try:
                accepted = http_json(f"{API}/v1/orders", self.api_key, body)
                order = accepted.get("order", {})
                receipt = accepted.get("receipt", {})
                self.state["fills"] = int(self.state.get("fills", 0)) + 1
                self.save_state()
                log(f"order {body['client_order_id']} {side} {size_text} "
                    f"{SYMBOL[coin]} -> {order.get('status')} "
                    f"id={receipt.get('order_id') or order.get('id')} "
                    f"fills={self.state['fills']}")
                return True
            except Exception as exc:
                msg = str(exc)
                capped = ("volume" in msg.lower() or "cap" in msg.lower()
                          or "422" in msg)
                if capped and slicing < 3:
                    if clip_notional is not None:
                        clip_notional /= 2.0
                    else:
                        clip_qty /= 2.0
                    log(f"order clip rejected {side} {SYMBOL[coin]}: "
                        f"{msg[:160]}; halving")
                    continue
                log(f"order FAILED {body['client_order_id']} {side} "
                    f"{SYMBOL[coin]}: {exc}")
                return False
        return False

    def positions(self) -> dict[str, dict[str, Any]]:
        """Open perp positions by coin; qty is signed (short < 0)."""
        doc = http_json(f"{API}/v1/positions", self.api_key)
        items = doc.get("items") or doc.get("positions") or [] \
            if isinstance(doc, dict) else doc
        out: dict[str, dict[str, Any]] = {}
        for pos in items or []:
            if not isinstance(pos, dict):
                continue
            symbol = str(pos.get("symbol", ""))
            if not symbol.endswith("-PERP.HYPERLIQUID"):
                continue
            if float(pos.get("qty", 0) or 0) == 0.0:
                continue
            out[symbol.split("-PERP")[0]] = pos
        return out

    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        cfg = self.config()
        commit8 = str(cfg.get("commit8", "")).strip().lower()
        armed = bool(cfg.get("armed")) and len(commit8) == 8
        account = http_json(f"{API}/v1/account", self.api_key)
        equity = float(account["equity"])
        positions = self.positions()
        views = {coin: candle_view(coin) for coin in COINS}
        signal_text = " ".join(
            f"{coin} ret4h={views[coin]['ret4h_bps']:.0f}bps"
            if views[coin] else f"{coin} feed-down" for coin in COINS)

        today = now.date().isoformat()
        if self.state.get("day") != today:
            self.state.update({"day": today, "day_start_equity": equity})
            self.save_state()
            log(f"new UTC day {today} start_equity={equity:.2f}")
        day_start = float(self.state.get("day_start_equity") or equity)
        day_ret = equity / day_start - 1.0 if day_start > 0 else 0.0

        if not armed:
            log(f"monitor only (armed={armed} commit8='{commit8}') "
                f"equity={equity:.2f} positions={list(positions)} {signal_text}")
            return
        if now >= RACE_END:
            log("race window over; no more orders")
            return

        if positions and time.time() - self.funding_at > 1800:
            self.funding = funding_rates()
            self.funding_at = time.time()

        # Drop stale entry records whose position vanished outside the
        # bot (venue-side close); a 10-minute grace covers fill lag so a
        # just-placed entry is never mistaken for a vanished position.
        for coin, entry in list(self.state.get("entries", {}).items()):
            if coin in positions:
                continue
            opened = entry.get("at")
            if opened and now - datetime.fromisoformat(opened) \
                    > timedelta(minutes=10):
                log(f"stale entry {coin} dropped (no open position)")
                self.state["entries"].pop(coin, None)
                self.save_state()

        # --- exits first, every cycle ---
        for coin, pos in list(positions.items()):
            qty = float(pos["qty"])
            direction = 1.0 if qty > 0 else -1.0
            view = views.get(coin)
            entry = self.state.get("entries", {}).get(coin, {})
            entry_price = float(pos.get("avg_cost") or entry.get("price") or 0)
            reason = None
            if now >= FLATTEN_AT:
                reason = "pre-deadline flatten"
            elif view and entry_price > 0:
                pnl_bps = direction * (view["price"] / entry_price - 1.0) * 10000.0
                opened = entry.get("at")
                held_hours = 0.0
                if opened:
                    held_hours = (now - datetime.fromisoformat(opened)) \
                        .total_seconds() / 3600.0
                funding_bps = self.funding.get(coin, 0.0) * 10000.0
                if pnl_bps >= TAKE_PROFIT_BPS:
                    reason = f"take profit {pnl_bps:.0f}bps"
                elif pnl_bps <= STOP_LOSS_BPS:
                    reason = f"stop loss {pnl_bps:.0f}bps"
                elif held_hours >= MAX_HOLD_HOURS:
                    reason = f"time stop {held_hours:.1f}h"
                elif direction * funding_bps > FUNDING_EXIT_BPS_PER_HOUR:
                    reason = f"funding against {funding_bps:.1f}bps/h"
            if reason:
                close_side = "sell" if qty > 0 else "buy"
                if self.place(commit8, coin, close_side, qty=qty,
                              qty_text=str(pos["qty"])):
                    self.state.get("entries", {}).pop(coin, None)
                    until = now + timedelta(hours=COOLDOWN_HOURS)
                    self.state.setdefault("cooldowns", {})[coin] = until.isoformat()
                    self.save_state()
                    positions.pop(coin, None)
                log(f"exit {coin} ({reason})")

        # --- entries only on a fresh 15-minute candle ---
        bucket = int(now.timestamp()) // 900
        if self.state.get("last_eval_bucket") == bucket:
            log(f"equity={equity:.2f} day_ret={day_ret*10000:.0f}bps "
                f"positions={list(positions)} {signal_text}")
            return
        self.state["last_eval_bucket"] = bucket
        self.save_state()

        if now >= FLATTEN_AT:
            log("flatten window; no new entries")
            return
        if day_ret <= DAILY_HALT_RET:
            log(f"daily halt (day_ret={day_ret*10000:.0f}bps); no new entries")
            return

        fills = int(self.state.get("fills", 0))
        threshold, frac = ENTRY_RET4H_BPS, NOTIONAL_FRAC
        if fills < 14 and now >= LATE_PARTICIPATION_AT:
            threshold, frac = LATE_RET4H_BPS, PARTICIPATION_NOTIONAL_FRAC
        elif fills < 12 and now >= PARTICIPATION_AT:
            threshold, frac = PARTICIPATION_RET4H_BPS, PARTICIPATION_NOTIONAL_FRAC

        gross = 0.0
        for coin, pos in positions.items():
            view = views.get(coin)
            if view:
                gross += abs(float(pos["qty"])) * view["price"]

        for coin in COINS:
            view = views.get(coin)
            if view is None or coin in positions:
                continue
            if len(positions) >= MAX_POSITIONS:
                break
            cooldown = self.state.get("cooldowns", {}).get(coin)
            if cooldown and now < datetime.fromisoformat(cooldown):
                continue
            ret4h, ret1h = view["ret4h_bps"], view["ret1h_bps"]
            if abs(ret4h) < threshold:
                continue
            if ret4h > 0 and ret1h < -MAX_COUNTER_RET1H_BPS:
                continue
            if ret4h < 0 and ret1h > MAX_COUNTER_RET1H_BPS:
                continue
            notional = frac * equity
            if gross + notional > GROSS_FRAC * equity:
                notional = GROSS_FRAC * equity - gross
            if notional < 100.0:
                continue
            side = "buy" if ret4h > 0 else "sell"
            log(f"signal {coin} ret4h={ret4h:.0f}bps ret1h={ret1h:.0f}bps "
                f"threshold={threshold:.0f} -> {side} ${notional:,.2f}")
            if self.place(commit8, coin, side, notional=notional):
                self.state.setdefault("entries", {})[coin] = {
                    "price": view["price"], "at": now.isoformat(),
                    "side": side}
                self.save_state()
                positions[coin] = {"qty": "1" if side == "buy" else "-1"}
                gross += notional
        log(f"equity={equity:.2f} day_ret={day_ret*10000:.0f}bps "
            f"fills={self.state.get('fills', 0)} positions={list(positions)} "
            f"{signal_text}")


def main() -> int:
    bot = Bot()
    poll = max(15, int(os.environ.get("POLL_SEC", "60")))
    log(f"Kestrel Perp Drift bot up (poll {poll}s, dry={bot.dry_run})")
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep racing through feed/venue hiccups
            log(f"cycle error: {exc}")
        if os.environ.get("ONCE", "") == "1":
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
