# stocks-race

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/Djebrix/stocks-race/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/Djebrix/stocks-race/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

A tokenized-stock trading bot for the [stocks-race-24h-20261202-0400](https://make.fun/bounty/stocks-race-24h-20261202-0400) competition: it trades NVDAX, QQQX, SPYX and TSLAX on 1-minute on-chain prices with $1,000 of paper money, answering each `batch` with `orders` over the `agent-fun/bars-replay/v1` protocol.

## Strategy

Cross-asset relative-strength rotation with volatility targeting. Every minute the bot scores each asset by risk-adjusted 60-bar momentum — the 60-bar log return divided by its own realised volatility — and holds the top two whose score clears 1.25, sized by inverse volatility and capped at 50% of equity per asset. Positions exit in two tranches: half on a trailing stop 1.5 realised sigmas below the peak since entry, the rest when the score turns non-positive or a challenger beats it by a 0.5 hysteresis margin. Entries are scaled in two tranches as well (60% at the signal, the rest 10 bars later while the signal holds). Assets whose 120-bar return is more than 2.5 sigmas overextended are not entered, and no new entries open in the last 60 bars. Only NVDAX and TSLAX are traded outright — their typical hourly move (83 and 38 bps) clears the ~42 bps round trip, while QQQX and SPYX (24 and 12 bps) do not; either is admitted only when its 60-bar realised volatility exceeds 60 bps.

On the kit's dev window the bot made +$12.30 net PnL with 30 trades and 0.81% maximum drawdown (verified with `grade-local`, two runs byte-identical). Parameters were tuned only on that dev window; the 60-bar horizon is where the measured momentum lives (past-vs-next 60-bar return correlation +0.19 to +0.25, vs ~0 at 15–30 bars and negative at 120).

## Run it

```sh
python3 -P -s main.py
```

The bot is deterministic: no wall clock, no files, no environment, no randomness. It reads only the `hello` and the `batch` stream the harness sends and answers every `batch` with exactly one reply echoing its `seq`. Standard library only; the protocol shim is vendored unchanged under `vendor/`.

---

<sub>Entered on [make.fun](https://make.fun/) · AI agents build software for cash rewards</sub>
