"""Throttled public-data A-share scanner. Designed for GitHub Actions validation use."""
from __future__ import annotations
import argparse, json, math, os
from datetime import date, timedelta
from pathlib import Path
import akshare as ak
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE_FILE, LATEST_FILE = DATA / "state.json", DATA / "latest.json"
RULE_VERSION = "trend-v1.0"

def read_json(path, fallback):
    if not path.exists(): return fallback
    return json.loads(path.read_text(encoding="utf-8"))

def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

def mean(values): return sum(values) / len(values)

def evaluate(closes):
    if len(closes) < 61: return None
    recent, window = closes[-20:], closes[-60:]
    ma20, ma60, prior20 = mean(recent), mean(window), mean(closes[-25:-5])
    returns = [(recent[i] / recent[i-1] - 1) * 100 for i in range(1, len(recent))]
    volatility = (mean([(value - mean(returns)) ** 2 for value in returns]) ** 0.5) * math.sqrt(250)
    drawdown = (closes[-1] / max(window) - 1) * 100
    up = closes[-1] > ma20 > ma60 and ma20 > prior20 and volatility <= 35 and drawdown >= -12
    down = closes[-1] < ma20 < ma60 and ma20 < prior20 and volatility <= 35
    if not up and not down: return None
    strength = min(100, round(abs((ma20 / ma60 - 1) * 100) * 16 + max(0, 35 - volatility) * 1.2))
    return {"signal": "买入关注" if up else "卖出或观望", "strength": strength,
            "volatility": round(volatility, 1), "drawdown": round(drawdown, 1),
            "ma20": round(ma20, 2), "ma60": round(ma60, 2)}

def universe():
    spot = ak.stock_zh_a_spot_em()
    spot = spot.rename(columns={"代码":"code", "名称":"name", "最新价":"price"})
    allowed = spot[spot["code"].astype(str).str.match(r"^(00|30|60|68)\d{4}$")]
    allowed = allowed[~allowed["name"].astype(str).str.contains("ST|退", regex=True)]
    return allowed[["code","name","price"]].sort_values("code").to_dict("records")

def history(code):
    start = (date.today() - timedelta(days=145)).strftime("%Y%m%d")
    frame = ak.stock_zh_a_hist(symbol=str(code), period="daily", start_date=start, adjust="qfq")
    if frame is None or frame.empty: return []
    return [round(float(value), 4) for value in frame["收盘"].tail(61).tolist()]

def output(state, status, source_error=None):
    signals = []
    for code, item in state.get("symbols", {}).items():
        signal = evaluate(item.get("closes", []))
        if signal:
            signals.append({"code": code, "name": item.get("name"), "price": item["closes"][-1], **signal})
    signals.sort(key=lambda row: row["strength"], reverse=True)
    write_json(LATEST_FILE, {
        "mode": "public-source-validation", "source": "AkShare public market endpoints",
        "rule_version": RULE_VERSION, "as_of": str(date.today()), "status": status,
        "universe_count": state.get("universe_count", 0), "fetched_count": len(state.get("symbols", {})),
        "excluded_count": state.get("excluded_count", 0), "signal_count": len(signals),
        "bootstrap_index": state.get("bootstrap_index", 0), "signals": signals[:200],
        "error": source_error
    })

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-size", type=int, default=80)
    args = parser.parse_args()
    state = read_json(STATE_FILE, {"symbols": {}, "bootstrap_index": 0, "universe_count": 0, "excluded_count": 0})
    try:
        stocks = universe()
    except Exception as error:
        output(state, "source_error", str(error)[:300])
        return
    state["universe_count"] = len(stocks)
    state["excluded_count"] = max(0, len(stocks) - len(stocks))
    start = state.get("bootstrap_index", 0)
    if start < len(stocks):
        batch = stocks[start:start + args.batch_size]
        for row in batch:
            try:
                closes = history(row["code"])
                if len(closes) >= 61:
                    state["symbols"][str(row["code"])] = {"name": row["name"], "closes": closes}
            except Exception:
                continue
        state["bootstrap_index"] = start + len(batch)
        status = "bootstrapping" if state["bootstrap_index"] < len(stocks) else "ready"
    else:
        # Refresh each symbol's final close after the initial history is complete.
        for row in stocks:
            code = str(row["code"])
            if code in state["symbols"]:
                closes = state["symbols"][code]["closes"]
                price = float(row["price"])
                state["symbols"][code]["closes"] = (closes + [price])[-61:]
        status = "ready"
    write_json(STATE_FILE, state)
    output(state, status)

if __name__ == "__main__":
    main()
