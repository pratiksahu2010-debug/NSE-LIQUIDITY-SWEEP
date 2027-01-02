from __future__ import annotations

import os
from math import isfinite
from datetime import time as dtime
from dataclasses import dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    api_key: str = ""
    client_code: str = ""
    password: str = ""
    totp_secret: str = ""
    public_ip: str = "127.0.0.1"
    universe_file: str = str(ROOT / "config/universe.txt")
    calendar_file: str = str(ROOT / "config/nse_calendar.json")
    session_open: str = "09:15"
    session_close: str = "15:45"
    port: int = 10000
    universe_size: int = 100
    rollover_days: int = 0
    queue_size: int = 20000
    grace_s: float = 5.0
    stale_s: float = 120.0
    verify_s: float = 60.0
    dead_feed_s: float = 30.0
    ping_s: float = 10.0
    pong_timeout_s: float = 35.0
    backoff_base_s: float = 1.0
    backoff_max_s: float = 60.0
    history_spacing_s: float = 1.0
    history_lag_s: float = 45.0
    tick_s: float = 1.0
    history_per_hour: int = 4500
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    render_external_url: str = ""  # set by Render
    ledger_path: str = str(ROOT / "data/signal-ledger.sqlite3")
    # strategy
    adx_min: float = 20.0
    max_extension_atr: float = 1.2
    stop_atr: float = 1.5
    stop_swing_lookback: int = 9
    stop_swing_buffer_atr: float = 0.1
    max_stop_atr: float = 2.5
    trail_atr: float = 2.0
    time_stop_min: int = 60
    cooldown_min: int = 30
    fresh_s: float = 180.0
    min_bars: int = 600
    entry_from: str = "09:30"
    entry_to: str = "14:45"
    square_off: str = "15:15"
    max_signals_per_bar: int = 5
    # P2: closed entry-candle quality thresholds (ratios of full candle range).
    entry_min_body_ratio: float = 0.55
    entry_max_opposing_wick_to_body: float = 0.5
    entry_close_position: float = 0.75
    # P3: relative volume uses only the prior closed candles for this instrument.
    volume_lookback_bars: int = 20
    volume_min_relative: float = 0.70
    volume_good_relative: float = 1.30
    volume_strong_relative: float = 1.50
    volume_very_high_relative: float = 2.00
    # P4: conservative sideways-regime filter on finalized 5m candles.
    regime_lookback_bars: int = 6
    regime_sideways_efficiency_max: float = 0.20
    regime_sideways_ema_gap_atr_max: float = 0.15
    regime_trending_efficiency_min: float = 0.35
    regime_trending_ema_gap_atr_min: float = 0.20
    # Selected 5-minute entry engines (all toggles are independently configurable).
    entry_engines_enabled: bool = True
    squeeze_enabled: bool = True
    volume_impulse_enabled: bool = True
    setup_volume_lookback: int = 20
    squeeze_min_bars: int = 5
    squeeze_recent_bars: int = 3
    squeeze_require_recent: bool = True
    squeeze_width_reference_bars: int = 20
    squeeze_width_max_pct: float = 0.04
    squeeze_width_median_ratio: float = 0.80
    squeeze_volume_multiple: float = 2.0
    squeeze_filter_volume: bool = True
    squeeze_filter_vwap: bool = True
    squeeze_filter_ema200: bool = True
    squeeze_filter_di: bool = True
    squeeze_filter_close_position: bool = True
    squeeze_filter_range: bool = True
    impulse_lookback_bars: int = 20
    impulse_volume_lookback: int = 20
    impulse_volume_multiple: float = 1.8
    impulse_min_body_ratio: float = 0.60
    impulse_adx_min: float = 20.0
    impulse_filter_candle: bool = True
    impulse_filter_volume: bool = True
    impulse_filter_vwap: bool = True
    impulse_filter_ema_stack: bool = True
    impulse_filter_adx: bool = True
    impulse_filter_di: bool = True
    impulse_filter_range: bool = True
    setup_max_range_atr: float = 2.0
    chop_filter_enabled: bool = True
    chop_lookback_bars: int = 20
    chop_sideways_efficiency_max: float = 0.20
    chop_sideways_ema_gap_atr_max: float = 0.15

    def __post_init__(self):
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, float) and not isfinite(value):
                raise ValueError(f"{item.name.upper()} must be finite")
        if self.port < 1 or self.port > 65535:
            raise ValueError("PORT must be between 1 and 65535")
        if self.universe_size < 1 or self.queue_size < 100:
            raise ValueError("universe_size must be positive and queue_size >= 100")
        if self.tick_s <= 0 or self.grace_s < 0 or self.stale_s <= 0:
            raise ValueError("invalid feed timing configuration")
        if self.min_bars < 600:
            raise ValueError("MIN_BARS must be >= 600 for the selected engines")
        if self.squeeze_min_bars < 5 or self.squeeze_recent_bars < 1:
            raise ValueError("squeeze requires at least 5 bars and a positive recency window")
        if self.setup_volume_lookback < 3 or self.impulse_lookback_bars < 5 or self.impulse_volume_lookback < 3:
            raise ValueError("invalid setup volume/breakout lookback")
        if not 0 < self.squeeze_volume_multiple or not 0 < self.impulse_volume_multiple:
            raise ValueError("volume multiples must be positive")
        if self.squeeze_width_reference_bars < 5 or not 0 < self.squeeze_width_max_pct or not 0 < self.squeeze_width_median_ratio:
            raise ValueError("invalid squeeze-width configuration")
        if not 0 <= self.chop_sideways_ema_gap_atr_max:
            raise ValueError("invalid choppy-market EMA-gap threshold")
        if not 0 < self.impulse_min_body_ratio <= 1 or self.setup_max_range_atr <= 0:
            raise ValueError("invalid candle/range filter configuration")
        if self.chop_lookback_bars < 4 or not 0 <= self.chop_sideways_efficiency_max < 1:
            raise ValueError("invalid choppy-market filter configuration")

        positive = {
            "stale_s": self.stale_s, "verify_s": self.verify_s,
            "dead_feed_s": self.dead_feed_s, "ping_s": self.ping_s,
            "pong_timeout_s": self.pong_timeout_s, "backoff_base_s": self.backoff_base_s,
            "backoff_max_s": self.backoff_max_s, "tick_s": self.tick_s,
            "fresh_s": self.fresh_s, "stop_atr": self.stop_atr,
            "max_stop_atr": self.max_stop_atr, "trail_atr": self.trail_atr,
            "max_extension_atr": self.max_extension_atr,
            "time_stop_min": self.time_stop_min, "cooldown_min": self.cooldown_min,
            "max_signals_per_bar": self.max_signals_per_bar,
            "history_per_hour": self.history_per_hour,
        }
        invalid = [name for name, value in positive.items()
                   if not isfinite(float(value)) or float(value) <= 0]
        if invalid:
            raise ValueError("configuration values must be finite and positive: " + ", ".join(invalid))
        if (self.grace_s < 0 or not isfinite(self.grace_s)
                or self.history_spacing_s < 0 or self.history_lag_s < 0):
            raise ValueError("grace, history spacing and history lag must be finite and non-negative")
        if self.backoff_max_s < self.backoff_base_s:
            raise ValueError("BACKOFF_MAX_S must be >= BACKOFF_BASE_S")
        if self.history_per_hour > 5000:
            raise ValueError("HISTORY_PER_HOUR must not exceed 5000")
        if self.rollover_days < 0:
            raise ValueError("ROLLOVER_DAYS must be non-negative")
        if self.stop_swing_lookback < 5 or self.stop_swing_buffer_atr < 0:
            raise ValueError("invalid swing-stop configuration")
        if self.max_stop_atr < self.stop_atr:
            raise ValueError("MAX_STOP_ATR must be >= STOP_ATR")
        if (not 0 < self.entry_min_body_ratio <= 1
                or not 0 < self.entry_max_opposing_wick_to_body <= 2
                or not 0.5 < self.entry_close_position <= 1):
            raise ValueError("invalid entry candle-quality thresholds")
        if (not 0 < self.volume_min_relative <= 1
                or not 1 <= self.volume_good_relative < self.volume_strong_relative
                or not self.volume_strong_relative < self.volume_very_high_relative):
            raise ValueError("invalid relative-volume thresholds")
        if (self.regime_lookback_bars < 4
                or not 0 <= self.regime_sideways_efficiency_max < self.regime_trending_efficiency_min <= 1
                or not 0 <= self.regime_sideways_ema_gap_atr_max < self.regime_trending_ema_gap_atr_min):
            raise ValueError("invalid market-regime thresholds")
        if self.squeeze_width_max_pct >= 1 or self.squeeze_width_median_ratio >= 1:
            raise ValueError("squeeze width thresholds must be below 1")
        if not 0 <= self.chop_sideways_ema_gap_atr_max:
            raise ValueError("invalid choppy-market EMA-gap threshold")
        if not 0 <= self.impulse_adx_min <= 100 or not 0 <= self.adx_min <= 100:
            raise ValueError("ADX thresholds must be between 0 and 100")
        parsed_times = {}
        for name in ("session_open", "session_close", "entry_from", "entry_to", "square_off"):
            try:
                parsed_times[name] = dtime.fromisoformat(getattr(self, name))
            except (TypeError, ValueError):
                raise ValueError(f"{name.upper()} must be a valid HH:MM time") from None
        if not (
            parsed_times["session_open"] < parsed_times["entry_from"]
            <= parsed_times["entry_to"] < parsed_times["square_off"]
            <= parsed_times["session_close"]
        ):
            raise ValueError("session, entry and square-off times must be ordered")
        if self.queue_size < 100:
            raise ValueError("QUEUE_SIZE must be >= 100")

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        names = {"api_key": "ANGEL_API_KEY", "client_code": "ANGEL_CLIENT_CODE",
                 "password": "ANGEL_PASSWORD", "totp_secret": "ANGEL_TOTP_SECRET"}
        kw = {}
        for f in fields(cls):
            v = env.get(names.get(f.name, f.name.upper()))
            if v is None or v == "":
                continue
            default = f.default
            if isinstance(default, bool):
                normalized = v.strip().lower()
                if normalized not in ("1", "true", "yes", "0", "false", "no"):
                    raise ValueError(f"{f.name.upper()} must be a boolean")
                kw[f.name] = normalized in ("1", "true", "yes")
            else:
                kw[f.name] = type(default)(v)
        return cls(**kw)

    def missing(self) -> list[str]:
        need = {"ANGEL_API_KEY": self.api_key, "ANGEL_CLIENT_CODE": self.client_code,
                "ANGEL_PASSWORD": self.password, "ANGEL_TOTP_SECRET": self.totp_secret}
        out = [k for k, v in need.items() if not v]
        need_tg = {"TELEGRAM_BOT_TOKEN": self.telegram_bot_token, "TELEGRAM_CHAT_ID": self.telegram_chat_id}
        return out + [k for k, v in need_tg.items() if not v]

    def __repr__(self):  # never let secrets reach a log line
        return "Config(<redacted>)"
