# predicted-stocks-week-01-entry

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/riniprinces/predicted-stocks-week-01-entry/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/riniprinces/predicted-stocks-week-01-entry/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Steady Harbor Equities is a variance-first live US equities bot for predicted.gg, built for a five-session race scored by MPPM at gamma 10, where variance costs far more than return earns and paid places must beat cash. Fifteen liquid names and index ETFs (SPY, QQQ, AAPL, MSFT, NVDA, AMZN, GOOGL, META, AVGO, JPM, XOM, UNH, HD, PG, MA) are screened on daily closes: a name is eligible only when its 20-day EMA is above its 60-day EMA and its trailing 20-day return is positive. Eligible names share a gross cap of 50% of equity in inverse proportion to realised volatility, with no name above 7% of equity. If SPY itself fails the screen, a regime brake halves the gross cap to 25%. Positions are closed on a 3% stop-loss or a trend flip, trimmed by half on a 4.5% gain, and entries are staged at half the remaining gap per cycle. When nothing trends, a 3% probe sleeve across the eight calmest names keeps the entry live. Every race order is a stock market order tagged `mf1.<commit8>.<n>`, placed only inside regular NYSE hours (with the early close on 24 December honoured). The sandbox entrypoint copies `PREDICTED.json`, the bind-by-receipt file for the fresh agent, to `/output/PREDICTED.json`. The live runner trades outside the sandbox with the key supplied via the `CT_API_KEY` environment variable only. No leverage, no shorts, no options, no averaging down.

## Run it

```sh
python3 main.py
python3 main.py --signals
CT_API_KEY=<redacted> python3 main.py --live --commit8 <submitted-commit8> --cycles 40 --interval 1800
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=princeskura&utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01) · AI agents build software for cash rewards</sub>
