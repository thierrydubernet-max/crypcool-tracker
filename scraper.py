#!/usr/bin/env python3
"""Collecte les cours du bandeau de crypcool.com (BTC, ETH, VRO en EUR)
et les ajoute a des fichiers CSV dedies (historique).

Le bandeau du site est alimente cote client par les flux Binance :
  - BTC : paire BTCEUR
  - ETH : paire ETHEUR
  - VRO : PAXGUSDT / EURUSDT / 31.1034768 (or au gramme en EUR)
Ce script reproduit exactement cette logique via l'API REST Binance.

Usage : python3 scraper.py [--data-dir DIR]
A planifier regulierement (cron toutes les 5 min par exemple).
"""

import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BINANCE_TICKER = "https://api.binance.com/api/v3/ticker/24hr?symbol={symbol}"
OZ_TO_G = 31.1034768
PARIS = ZoneInfo("Europe/Paris")

ASSETS = {
    "BTC": {"csv": "btc.csv", "symbols": ["BTCEUR"]},
    "ETH": {"csv": "eth.csv", "symbols": ["ETHEUR"]},
    "VRO": {"csv": "vro.csv", "symbols": ["PAXGUSDT", "EURUSDT"], "gold_per_gram": True},
}


def fetch_ticker(symbol, retries=3):
    url = BINANCE_TICKER.format(symbol=symbol)
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)
            return float(data["lastPrice"]), float(data["priceChangePercent"])
        except Exception as exc:
            if attempt == retries:
                raise
            time.sleep(2 * attempt)


def compute_price(asset):
    cfg = ASSETS[asset]
    if cfg.get("gold_per_gram"):
        paxg_price, paxg_pct = fetch_ticker("PAXGUSDT")
        eur_price, eur_pct = fetch_ticker("EURUSDT")
        if eur_price <= 0:
            raise ValueError("EURUSDT invalide")
        price = paxg_price / eur_price / OZ_TO_G
        pct = ((1 + paxg_pct / 100) / (1 + eur_pct / 100) - 1) * 100
        return price, pct
    price, pct = fetch_ticker(cfg["symbols"][0])
    return price, pct


def append_csv(path, row):
    write_header = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if write_header:
            writer.writerow(["timestamp", "price_eur", "pct_24h", "source"])
        writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(description="Scrape le bandeau crypcool.com vers des CSV")
    parser.add_argument("--data-dir", default=os.path.join(os.path.dirname(__file__), "data"))
    args = parser.parse_args()

    os.makedirs(args.data_dir, exist_ok=True)
    now = datetime.now(PARIS)
    timestamp = now.isoformat(timespec="seconds")

    for asset, cfg in ASSETS.items():
        try:
            price, pct = compute_price(asset)
        except Exception as exc:
            print(f"[{timestamp}] ERREUR {asset}: {exc}", file=sys.stderr)
            continue
        path = os.path.join(args.data_dir, cfg["csv"])
        append_csv(path, [timestamp, f"{price:.6f}", f"{pct:.4f}", "binance:crypcool-bandeau"])
        print(f"[{timestamp}] {asset}: {price:.4f} EUR  ({pct:+.2f}% 24h) -> {path}")


if __name__ == "__main__":
    main()
