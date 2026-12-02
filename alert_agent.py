#!/usr/bin/env python3
"""Agent d'alerte : envoie un email Gmail quand un seuil BAS est franchi.

Deux types de seuils, configurables par actif dans config.json :
  - "absolute_low"          : niveau absolu en EUR (prix actuel <= seuil)
  - "drop_vs_prev_day_pct"  : baisse en % par rapport au dernier cours
                              enregistre le jour precedent (Europe/Paris)

L'email est envoye via SMTP Gmail (smtp.gmail.com:587, STARTTLS) avec :
  - GMAIL_ADDRESS       : adresse Gmail emettrice
  - GMAIL_APP_PASSWORD  : mot de passe d'application (16 caracteres)
  - ALERT_EMAIL_TO      : destinataire (defaut = GMAIL_ADDRESS)

Usage :
  python3 alert_agent.py --config config.json            # envoi reel
  python3 alert_agent.py --config config.json --dry-run  # affiche sans envoyer
"""

import argparse
import csv
import json
import os
import smtplib
import sys
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
HERE = os.path.dirname(os.path.abspath(__file__))


def load_csv(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                rows.append({
                    "ts": datetime.fromisoformat(row["timestamp"]),
                    "price": float(row["price_eur"]),
                    "pct_24h": float(row["pct_24h"]),
                })
            except (KeyError, ValueError):
                continue
    return rows


def previous_day_price(rows, now):
    today = now.astimezone(PARIS).date()
    yesterday = today - timedelta(days=1)
    candidates = [r for r in rows if r["ts"].astimezone(PARIS).date() == yesterday]
    if not candidates:
        candidates = [r for r in rows if r["ts"].astimezone(PARIS).date() < today]
    if not candidates:
        return None
    return max(candidates, key=lambda r: r["ts"])["price"]


def check_thresholds(config, data_dir, now):
    alerts = []
    for asset, rules in config.get("thresholds", {}).items():
        path = os.path.join(data_dir, rules.get("csv", f"{asset.lower()}.csv"))
        rows = load_csv(path)
        if not rows:
            continue
        latest = max(rows, key=lambda r: r["ts"])
        price, ts = latest["price"], latest["ts"]

        abs_low = rules.get("absolute_low")
        if abs_low is not None and price <= float(abs_low):
            alerts.append({
                "asset": asset, "rule": "absolute_low",
                "detail": f"cours {price:.2f} EUR <= seuil bas {float(abs_low):.2f} EUR",
                "price": price, "ts": ts,
            })

        abs_high = rules.get("absolute_high")
        if abs_high is not None and price >= float(abs_high):
            alerts.append({
                "asset": asset, "rule": "absolute_high",
                "detail": f"cours {price:.2f} EUR >= seuil haut {float(abs_high):.2f} EUR",
                "price": price, "ts": ts,
            })

        drop_pct = rules.get("drop_vs_prev_day_pct")
        if drop_pct is not None:
            prev = previous_day_price(rows, now)
            if prev and prev > 0:
                change = (price - prev) / prev * 100
                if change <= -float(drop_pct):
                    alerts.append({
                        "asset": asset, "rule": "drop_vs_prev_day_pct",
                        "detail": f"cours {price:.2f} EUR, {change:+.2f}% vs veille ({prev:.2f} EUR), seuil -{float(drop_pct):.2f}%",
                        "price": price, "ts": ts,
                    })
    return alerts


def already_sent(state_path, alert, now, resend_after_minutes):
    if not os.path.exists(state_path):
        return False
    try:
        with open(state_path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return False
    key = f"{alert['asset']}:{alert['rule']}:{now.astimezone(PARIS).date().isoformat()}"
    last = state.get(key)
    if not last:
        return False
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return False
    return (now - last_dt).total_seconds() < resend_after_minutes * 60


def mark_sent(state_path, alert, now):
    state = {}
    if os.path.exists(state_path):
        try:
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh)
        except (json.JSONDecodeError, OSError):
            state = {}
    key = f"{alert['asset']}:{alert['rule']}:{now.astimezone(PARIS).date().isoformat()}"
    state[key] = now.isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)


def build_email(alerts, sender, recipient, now):
    lines = [
        "Bonjour,",
        "",
        "Un seuil bas a ete franchi sur le bandeau crypcool.com :",
        "",
    ]
    for a in alerts:
        lines.append(f"- {a['asset']} : {a['detail']} (releve du {a['ts'].astimezone(PARIS).strftime('%d/%m/%Y %H:%M')})")
    lines += ["", "Historique disponible dans les fichiers CSV du dossier data/.", "", "Agent crypcool-tracker"]

    msg = EmailMessage()
    assets = ", ".join(sorted({a["asset"] for a in alerts}))
    msg["Subject"] = f"[ALERTE] Seuil franchi - {assets} - {now.astimezone(PARIS).strftime('%d/%m/%Y %H:%M')}"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content("\n".join(lines))
    return msg


def send_gmail(msg, sender, app_password):
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
        server.starttls()
        server.login(sender, app_password)
        server.send_message(msg)


def main():
    parser = argparse.ArgumentParser(description="Alerte email Gmail sur seuils bas BTC/ETH/VRO")
    parser.add_argument("--config", default=os.path.join(HERE, "config.json"))
    parser.add_argument("--data-dir", default=os.path.join(HERE, "data"))
    parser.add_argument("--state-file", default=os.path.join(HERE, "state", "alerts.json"))
    parser.add_argument("--dry-run", action="store_true", help="affiche les alertes sans envoyer d'email")
    args = parser.parse_args()

    with open(args.config, encoding="utf-8") as fh:
        config = json.load(fh)

    now = datetime.now(PARIS)
    alerts = check_thresholds(config, args.data_dir, now)
    if not alerts:
        print(f"[{now.isoformat(timespec='seconds')}] Aucun seuil bas franchi.")
        return 0

    resend_after = int(config.get("resend_after_minutes", 60))
    fresh = [a for a in alerts if not already_sent(args.state_file, a, now, resend_after)]
    for a in alerts:
        status = "ENVOYEE (deja alerte aujourd'hui, renvoi ignore)" if a not in fresh else "NOUVELLE"
        print(f"[{now.isoformat(timespec='seconds')}] ALERTE {a['asset']} ({a['rule']}) {status}: {a['detail']}")

    if not fresh:
        return 0

    msg = build_email(fresh, os.environ.get("GMAIL_ADDRESS", "crypcool-tracker"), os.environ.get("ALERT_EMAIL_TO", os.environ.get("GMAIL_ADDRESS", "")), now)

    if args.dry_run:
        print("\n--- MODE DRY-RUN : email non envoye ---")
        print(msg)
        return 0

    sender = os.environ.get("GMAIL_ADDRESS")
    app_password = os.environ.get("GMAIL_APP_PASSWORD")
    if not sender or not app_password:
        print("ERREUR: definissez GMAIL_ADDRESS et GMAIL_APP_PASSWORD (mot de passe d'application Gmail).", file=sys.stderr)
        return 2
    recipient = os.environ.get("ALERT_EMAIL_TO", sender)

    msg["From"] = sender
    msg["To"] = recipient
    send_gmail(msg, sender, app_password)
    for a in fresh:
        mark_sent(args.state_file, a, now)
    print(f"Email envoye a {recipient} ({len(fresh)} alerte(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
