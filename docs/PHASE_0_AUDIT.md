# Historical Phase 0 audit — superseded

This document described an earlier liquidity-sweep/CVD/MSS design and is retained only as
historical project history. It is not the specification for the current application.

The active implementation is a **5-minute-only, signal-only** NSE F&O scanner using Squeeze
Breakout and Volume Impulse. It does not contain a 1-minute sweep stage or 15-minute context
pipeline. See [README.md](../README.md) for current behavior and [AUDIT_REPORT.md](../AUDIT_REPORT.md)
for the current source audit and remaining operational limitations.
