# Solana 1H Bar Paper Sprint (Dec 26) bot

[![Competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
[![Rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/ellenhuang-makefun/sol-sprint-dec26/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
[![Reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/ellenhuang-makefun/sol-sprint-dec26/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)

Competition: https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c

A deterministic paper-trading bot for make.fun's `solana-bars-1h`
template. Paper money only; no real funds are traded.

## Strategy

- Gross exposure follows market breadth (share of names with a positive
  18-bar return): defensive in a falling tape, near-full in a broad rally.
- Names are ranked by volatility-normalised 6h/18h relative strength,
  with a small capped bonus for a bounded pullback that has not broken
  its longer trend, and a tiny breakout bonus.
- Top 4 names, inverse-volatility sizing capped at 24% each, hysteresis
  so held names ranked in the top 6 stay, 12-bar rebalances.
- Volatility-scaled entry and trailing stops checked every bar, with a
  10-bar cooldown after a stop. Buys respect a pool-impact ceiling.
- Decisions use only bars already seen; orders fill at the next bar's
  open under the house market model.

## Layout

- `main.py` — the bot (Python standard library only).
- `vendor/makefun_bars.py` — the kit SDK shim, vendored as instructed.

## License

MIT, see `LICENSE`.
