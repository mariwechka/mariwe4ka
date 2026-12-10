# OKX BTC/USDT fixtures

Public OKX spot history from `GET /api/v5/market/history-candles`. Pages were requested starting strictly before 2026-12-01 00:00 UTC. Only confirmed candles were kept. The timestamps are in milliseconds and the series have no gaps.

| File | Rows | First timestamp | Last timestamp |
| --- | ---: | ---: | ---: |
| `okx_btcusdt_15m.csv.gz` | 3300 | 1793113200000 | 1796082300000 |
| `okx_btcusdt_1h.csv.gz` | 1200 | 1791763200000 | 1796079600000 |

These files are loaded by the offline test suite.
