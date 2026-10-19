# Secret Trading - Autonomous Institutional Order Flow & Liquidation Trading Terminal

Secret Trading is an institutional-grade automated algorithmic trading terminal for Crypto CFDs (e.g. BTCUSD / BTCUSDT) integrating Binance Futures Level 2 depth & liquidation feeds with MetaTrader 5 execution.

---

### Core Safeguards & Features

1. **Strict Single-Entry Protection (Anti-Double-Entry)**:
   - Enforces a concurrency lock and account position check.
   - If an open position exists in any direction (BUY or SELL), no new trade will execute until the active position is fully closed and settled.

2. **Resilient Stop Loss (SL) Engine**:
   - Fixed Stop Loss (USD/points) or Volatility-Adjusted ATR Stop Loss.
   - Prevents Stop Loss squeezing: SL is never squeezed tight against near-market walls.
   - Breathing room guarantee: SL distance is preserved even during institutional wall anchoring.

3. **Institutional Order Flow & Liquidation Mapping**:
   - **Big Orders Radar**: Pre-maps resting institutional limit orders (Whale Blocks) across order book depth.
   - **Multi-Tier Depth Imbalance**: Evaluates 0.25%, 0.50%, 1.00%, 2.50%, and 5.00% depth layers.
   - **Liquidation Heatmap & Zones**: Identifies 100x, 50x, 25x, and 10x long cascade and short squeeze zones in advance.
   - **Live Force Orders**: Real-time WebSocket stream of Binance Futures liquidations.

---

### Running the Terminal

To start the bot, run:
```cmd
run_bot.bat
```
