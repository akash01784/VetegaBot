# Project Definition: Autonomous Institutional Order Flow Trading Terminal

## 1. Project Overview
Build a standalone Windows desktop application for autonomous algorithmic trading. The system must ingest real-time Level 2 (Order Book) and trade data from crypto exchanges (Binance/Bybit), analyze the order flow to identify institutional-sized buyers and sellers (liquidity pools/order blocks), and execute mirrored or calculated trades on standard Forex/CFD platforms (MT5/Exness) via their APIs. 

The software must run entirely autonomously with dynamic risk management, trailing stops, and a Windows GUI for configuration.

## 2. Technology Stack
*   **Backend & Logic:** Python 3.11+ (Optimal for data science and trading APIs).
*   **GUI Framework:** `CustomTkinter` or `PyQt6` (For a modern, standalone Windows interface).
*   **Data Ingestion:** `ccxt.pro` (async WebSockets for Binance/Bybit) or `python-binance`.
*   **Trade Execution:** `MetaTrader5` (Official MT5 Python library for Exness/Forex execution).
*   **Data Processing:** `pandas`, `numpy`, `asyncio`.
*   **Packaging:** `PyInstaller` (To compile into a standalone `.exe` for Windows).

## 3. Core Architecture & Modules
Please implement the system using the following modular architecture:

### Module A: Data Ingestion (The Sensor)
*   Establish async WebSocket connections to Binance/Bybit.
*   Stream **Level 2 Order Book (Depth)** and **Recent Trades**.
*   Maintain a local, real-time updated snapshot of the order book.
*   Allow dynamic symbol configuration (e.g., mapping Crypto `BTCUSDT` data to MT5 `BTCUSD` execution).

### Module B: The "Whale" Detection Algorithm (The Brain)
Develop an algorithm to detect large buyer/seller order points. Implement these specific checks:
1.  **Order Book Imbalance:** Calculate the ratio of resting bid volume vs. ask volume within 1% of the current price. 
2.  **Liquidity Wall Detection:** Scan the L2 order book for abnormally large limit orders (e.g., volume > 3 standard deviations above the rolling average) to identify Support/Resistance walls.
3.  **Aggressive Market Orders:** Monitor the live trades feed for sudden, massive market executions (whale market buying/selling) that eat through liquidity walls.
4.  **Signal Generation:** Generate a `BUY` signal when price approaches a massive Bid wall (Support) and bounces, or a `SELL` signal at an Ask wall (Resistance).

### Module C: Execution Engine (The Hand)
*   Connect directly to the MetaTrader 5 Terminal running locally on the Windows machine.
*   Authenticate using the user's Exness/Broker account details.
*   Map the trading signals generated from Binance data to the correct MT5 symbol.
*   Handle order placement, modification, and cancellation asynchronously.

### Module D: Dynamic Risk Management (The Shield)
Apply the following rules autonomously to every executed trade:
1.  **ATR-Based SL/TP:** Calculate the Average True Range (ATR) on a 5m/15m timeframe. Set initial Stop Loss (SL) at 1.5x ATR and Take Profit (TP) at 3x ATR (1:2 Risk/Reward).
2.  **Order Block Anchoring:** Alternatively, place the SL just below/above the detected "Whale" liquidity wall. If the wall is pulled/cancelled, exit the trade.
3.  **Break-Even Shift (Shift on Demand):** Once the trade reaches 1x ATR in profit, automatically modify the MT5 order to move the Stop Loss to the entry price.
4.  **Trailing Stop:** Once the trade hits 2x ATR in profit, activate a trailing stop that trails the current price by 1x ATR.

### Module E: Windows GUI (The Dashboard)
Create a clean, multi-tabbed interface with:
*   **Configuration Tab:** Input fields for MT5 Login, Password, Server, and API Keys for Binance/Bybit.
*   **Risk Settings Tab:** Sliders/inputs for Risk per trade (%), Max Drawdown, ATR multipliers, and Whale Volume thresholds.
*   **Live Market Tab:** A real-time data grid showing current Order Book Imbalance, detected Liquidity Walls, and active signals.
*   **Terminal/Logs:** A scrolling text widget showing system logs, order executions, and connection statuses.

## 4. Step-by-Step Implementation Plan
To build this, please proceed in the following steps. Wait for my confirmation after completing each step before moving to the next.

*   **Step 1:** Setup the project structure, dependencies, and build the basic Windows GUI using `CustomTkinter`.
*   **Step 2:** Implement the MT5 Execution class (Module C). Write functions to open, modify, and close positions, and test the connection.
*   **Step 3:** Implement the WebSocket Data Ingestion class (Module A) using `ccxt` or `asyncio` to stream Binance/Bybit order book data.
*   **Step 4:** Build the algorithmic logic (Module B and D). Combine the streaming data with the math to detect walls and calculate ATR for dynamic SL/TP.
*   **Step 5:** Wire all modules together into the main `asyncio` event loop. Connect the GUI to the background tasks so the UI doesn't freeze while trading.
*   **Step 6:** Add PyInstaller configuration to compile the final `.exe`.

Please start with Step 1: generate the Python directory structure, the `requirements.txt`, and the initial GUI code.