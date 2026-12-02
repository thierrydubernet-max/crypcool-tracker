"""Extraction des cours du bandeau crypcool.com (BTC, ETH, VRO en EUR) avec historique CSV
et alerte email Gmail en cas de franchissement de seuil.

Logique identique au bandeau du site (flux Binance) :
  - BTC : paire BTCEUR
  - ETH : paire ETHEUR
  - VRO : PAXGUSDT / EURUSDT / 31.1034768 (or au gramme en EUR)

Livraison (tourne sans utilisateur, depuis le run planifie, via les secrets workspace
bindes au deploiement en variables d'env) :
- email via l'API REST Gmail avec GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN
  (meme compte que le projet fund-price-tracker) ;
- historique CSV (data/btc.csv, data/eth.csv, data/vro.csv) et etat des alertes
  (state/alerts.json) commites dans le depot GitHub via l'API REST avec GITHUB_PAT,
  sur la branche dediee data-history (main est protegee).
"""

import base64
import csv
import io
import json
import os
import re
from datetime import timedelta

import pydantic

import mistralai.workflows as workflows

with workflows.workflow.unsafe.imports_passed_through():
    import httpx

BINANCE_TICKER = "https://api.binance.com/api/v3/ticker/24hr?symbol={symbol}"
OZ_TO_G = 31.1034768

GITHUB_API = "https://api.github.com"
GMAIL_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

USER_AGENT = "Mozilla/5.0 (crypcool-tracker)"
CSV_HEADER = "timestamp,price_eur,pct_24h,source"

DEFAULT_THRESHOLDS: dict = {
    "BTC": {"csv": "data/btc.csv", "absolute_low": 50000, "absolute_high": 80000, "drop_vs_prev_day_pct": 5},
    "ETH": {"csv": "data/eth.csv", "absolute_low": 1500, "absolute_high": 3000, "drop_vs_prev_day_pct": 7},
    "VRO": {"csv": "data/vro.csv", "absolute_low": 100, "absolute_high": 130, "drop_vs_prev_day_pct": 3},
}


class CrypcoolInput(pydantic.BaseModel):
    email_to: list[str] = []
    send_email: bool = True
    record_github: bool = True
    github_repo: str = "thierrydubernet-max/crypcool-tracker"
    github_branch: str = "data-history"
    thresholds: dict = DEFAULT_THRESHOLDS
    resend_after_minutes: int = 60


class AssetPrice(pydantic.BaseModel):
    price: float
    pct_24h: float


class Alert(pydantic.BaseModel):
    asset: str
    rule: str
    detail: str


class CrypcoolReport(pydantic.BaseModel):
    prices: dict[str, AssetPrice]
    alerts: list[Alert] = []
    email_sent: bool = False
    email_message_id: str | None = None
    email_error: str | None = None
    github_recorded: bool = False
    github_error: str | None = None


def parse_fr_number(text: str) -> float:
    text = text.strip().replace(" ", "").replace("\u00a0", "")
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    return float(text)


def append_csv_row(existing: str | None, timestamp: str, price: float, pct: float) -> str:
    rows: list[list[str]] = []
    if existing and existing.strip():
        rows = list(csv.reader(io.StringIO(existing)))
        if rows and rows[0] and rows[0][0] == "timestamp":
            rows = rows[1:]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_HEADER.split(","))
    for row in rows:
        writer.writerow(row)
    writer.writerow([timestamp, f"{price:.6f}", f"{pct:.4f}", "binance:crypcool-bandeau"])
    return out.getvalue()


def parse_csv_history(text: str | None) -> list[dict]:
    if not text or not text.strip():
        return []
    rows = list(csv.DictReader(io.StringIO(text)))
    out = []
    for row in rows:
        try:
            out.append({"ts": row["timestamp"], "price": float(row["price_eur"])})
        except (KeyError, ValueError):
            continue
    return out


def evaluate_thresholds(
    prices: dict[str, AssetPrice],
    histories: dict[str, list[dict]],
    thresholds: dict,
    state: dict,
    now_iso: str,
    resend_after_minutes: int,
) -> tuple[list[Alert], dict]:
    """Fonction pure : seuils bas/hauts absolus et baisse vs veille. Renvoie les alertes
    nouvelles (non deja envoyees aujourd'hui selon l'etat) et l'etat mis a jour."""
    from datetime import datetime, timedelta as td
    from zoneinfo import ZoneInfo

    paris = ZoneInfo("Europe/Paris")
    now = datetime.fromisoformat(now_iso)
    today = now.astimezone(paris).date()
    yesterday = today - td(days=1)
    fresh: list[Alert] = []
    new_state = dict(state)
    for asset, rules in thresholds.items():
        current = prices.get(asset)
        if current is None:
            continue
        price = current.price
        abs_low = rules.get("absolute_low")
        if abs_low is not None and price <= float(abs_low):
            fresh.append(Alert(asset=asset, rule="absolute_low", detail=f"cours {price:.2f} EUR <= seuil bas {float(abs_low):.2f} EUR"))
        abs_high = rules.get("absolute_high")
        if abs_high is not None and price >= float(abs_high):
            fresh.append(Alert(asset=asset, rule="absolute_high", detail=f"cours {price:.2f} EUR >= seuil haut {float(abs_high):.2f} EUR"))
        drop = rules.get("drop_vs_prev_day_pct")
        if drop is not None:
            hist = histories.get(asset, [])
            prev_rows = [r for r in hist if datetime.fromisoformat(r["ts"]).astimezone(paris).date() == yesterday]
            if not prev_rows:
                prev_rows = [r for r in hist if datetime.fromisoformat(r["ts"]).astimezone(paris).date() < today]
            if prev_rows:
                prev = max(prev_rows, key=lambda r: r["ts"])["price"]
                if prev > 0:
                    change = (price - prev) / prev * 100
                    if change <= -float(drop):
                        fresh.append(Alert(asset=asset, rule="drop_vs_prev_day_pct", detail=f"cours {price:.2f} EUR, {change:+.2f}% vs veille ({prev:.2f} EUR), seuil -{float(drop):.2f}%"))
    kept: list[Alert] = []
    for alert in fresh:
        key = f"{alert.asset}:{alert.rule}:{today.isoformat()}"
        last = new_state.get(key)
        if last:
            try:
                last_dt = datetime.fromisoformat(last)
                if (now - last_dt).total_seconds() < resend_after_minutes * 60:
                    continue
            except ValueError:
                pass
        new_state[key] = now_iso
        kept.append(alert)
    return kept, new_state


def compose_alert_email(prices: dict[str, AssetPrice], alerts: list[Alert], now_iso: str) -> tuple[str, str]:
    assets = ", ".join(sorted({a.asset for a in alerts}))
    subject = f"[ALERTE] Seuil franchi - {assets} - {now_iso[:16]}"
    lines = ["Bonjour,", "", "Un seuil a ete franchi sur le bandeau crypcool.com :", ""]
    for a in alerts:
        lines.append(f"- {a.asset} : {a.detail}")
    lines += ["", "Cours actuels : " + ", ".join(f"{k} {v.price:.2f} EUR ({v.pct_24h:+.2f}% 24h)" for k, v in prices.items()), "", "Historique CSV : branche data-history du depot crypcool-tracker.", "", "Agent crypcool-tracker (workflow planifie)"]
    return subject, "\n".join(lines)


def build_rfc822(to: list[str], subject: str, body: str) -> str:
    return "\r\n".join([
        f"To: {', '.join(to)}",
        f"Subject: {subject}",
        "MIME-Version: 1.0",
        'Content-Type: text/plain; charset="UTF-8"',
        "",
        body,
    ])


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


@workflows.activity(name="fetch-binance-prices", start_to_close_timeout=timedelta(seconds=60), retry_policy_max_attempts=3)
async def fetch_binance_prices() -> dict[str, AssetPrice]:
    async def ticker(symbol: str, client: httpx.AsyncClient) -> tuple[float, float]:
        resp = await client.get(BINANCE_TICKER.format(symbol=symbol), headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
        data = resp.json()
        return float(data["lastPrice"]), float(data["priceChangePercent"])

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        btc = await ticker("BTCEUR", client)
        eth = await ticker("ETHEUR", client)
        paxg = await ticker("PAXGUSDT", client)
        eurusdt = await ticker("EURUSDT", client)
    if eurusdt[0] <= 0:
        raise workflows.WorkflowError("EURUSDT invalide", non_retryable=True)
    vro_price = paxg[0] / eurusdt[0] / OZ_TO_G
    vro_pct = ((1 + paxg[1] / 100) / (1 + eurusdt[1] / 100) - 1) * 100
    return {
        "BTC": AssetPrice(price=btc[0], pct_24h=btc[1]),
        "ETH": AssetPrice(price=eth[0], pct_24h=eth[1]),
        "VRO": AssetPrice(price=vro_price, pct_24h=vro_pct),
    }


@workflows.activity(name="github-get-file", start_to_close_timeout=timedelta(seconds=60), retry_policy_max_attempts=2)
async def github_get_file(repo: str, branch: str, path: str) -> str | None:
    pat = os.environ.get("GITHUB_PAT")
    if not pat:
        raise RuntimeError("GITHUB_PAT is not bound to the deployment")
    headers = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json", "User-Agent": "crypcool-tracker"}
    async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:
        resp = await client.get(f"{GITHUB_API}/repos/{repo}/contents/{path}", params={"ref": branch})
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        payload = resp.json()
        return base64.b64decode(payload["content"]).decode("utf-8"), payload.get("sha")


@workflows.activity(name="github-put-file", start_to_close_timeout=timedelta(seconds=60), retry_policy_max_attempts=2)
async def github_put_file(repo: str, branch: str, path: str, content: str, message: str, sha: str | None = None) -> bool:
    pat = os.environ.get("GITHUB_PAT")
    if not pat:
        raise RuntimeError("GITHUB_PAT is not bound to the deployment")
    headers = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json", "User-Agent": "crypcool-tracker"}
    body: dict[str, object] = {
        "message": message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if sha:
        body["sha"] = sha
    async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:
        resp = await client.put(f"{GITHUB_API}/repos/{repo}/contents/{path}", json=body)
        resp.raise_for_status()
        return True


@workflows.activity(name="record-prices-github", start_to_close_timeout=timedelta(seconds=120), retry_policy_max_attempts=2)
async def record_prices_github(repo: str, branch: str, prices: dict[str, AssetPrice], timestamp: str) -> bool:
    for asset, cfg_path in (("BTC", "data/btc.csv"), ("ETH", "data/eth.csv"), ("VRO", "data/vro.csv")):
        got = await github_get_file(repo, branch, cfg_path)
        existing = got[0] if got else None
        sha = got[1] if got else None
        p = prices[asset]
        csv_text = append_csv_row(existing, timestamp, p.price, p.pct_24h)
        await github_put_file(repo, branch, cfg_path, csv_text, f"chore: {asset} = {p.price:.4f} EUR ({timestamp})", sha)
    return True


@workflows.activity(name="send-alert-email-api", start_to_close_timeout=timedelta(seconds=60), retry_policy_max_attempts=2)
async def send_alert_email_api(to: list[str], subject: str, body: str) -> str | None:
    client_id = os.environ.get("GMAIL_CLIENT_ID")
    client_secret = os.environ.get("GMAIL_CLIENT_SECRET")
    refresh_token = os.environ.get("GMAIL_REFRESH_TOKEN")
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError("GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN are not bound to the deployment")
    async with httpx.AsyncClient(timeout=30.0) as client:
        token_resp = await client.post(GMAIL_TOKEN_URL, data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
        token_resp.raise_for_status()
        access_token = token_resp.json()["access_token"]
        raw = _b64url(build_rfc822(to, subject, body).encode("utf-8"))
        send_resp = await client.post(GMAIL_SEND_URL, headers={"Authorization": f"Bearer {access_token}"}, json={"raw": raw})
        send_resp.raise_for_status()
        return send_resp.json().get("id")


@workflows.workflow.define(name="crypcool-bandeau")
class CrypcoolBandeauWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, input: CrypcoolInput) -> CrypcoolReport:
        prices = await fetch_binance_prices()
        report = CrypcoolReport(prices=prices)
        now = workflows.workflow.now().isoformat(timespec="seconds")

        histories: dict[str, list[dict]] = {}
        state: dict = {}
        if input.record_github:
            try:
                for asset, rules in input.thresholds.items():
                    got = await github_get_file(input.github_repo, input.github_branch, rules.get("csv", f"data/{asset.lower()}.csv"))
                    histories[asset] = parse_csv_history(got[0] if got else None)
                state_got = await github_get_file(input.github_repo, input.github_branch, "state/alerts.json")
                if state_got and state_got[0]:
                    state = json.loads(state_got[0])
                await record_prices_github(input.github_repo, input.github_branch, prices, now)
                report.github_recorded = True
            except Exception as exc:
                report.github_error = f"{type(exc).__name__}: {exc}"

        alerts, new_state = evaluate_thresholds(prices, histories, input.thresholds, state, now, input.resend_after_minutes)
        report.alerts = alerts

        if alerts and input.send_email and input.email_to:
            subject, body = compose_alert_email(prices, alerts, now)
            try:
                report.email_message_id = await send_alert_email_api(input.email_to, subject, body)
                report.email_sent = True
                if input.record_github:
                    try:
                        await github_put_file(input.github_repo, input.github_branch, "state/alerts.json", json.dumps(new_state, indent=2, ensure_ascii=False), f"chore: alertes {now}", None)
                    except Exception:
                        pass
            except Exception as exc:
                report.email_error = f"{type(exc).__name__}: {exc}"
        return report
