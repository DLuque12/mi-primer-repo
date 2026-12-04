from __future__ import annotations

import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from telegram_utils import load_json, load_subscribers, send_telegram

SOURCE_URL = "https://eldolar.pe/"
COMPARE_URL = "https://eldolar.pe/cambio-online"
LIMA = ZoneInfo("America/Lima")
THRESHOLD = Decimal(os.getenv("USD_BUY_THRESHOLD", "3.380"))
MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4,
    "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}


def number(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace("S/", "").replace(",", ".").strip())
        return value if Decimal("2.50") < value < Decimal("5.00") else None
    except (InvalidOperation, ValueError):
        return None


def quote_from_html(html_text: str, now: datetime | None = None) -> dict:
    """Solo la cotización de VENTA (soles que pagas por cada USD)."""
    now = now or datetime.now(LIMA)
    soup = BeautifulSoup(html_text, "html.parser")
    text = " ".join(soup.stripped_strings)
    lower = text.lower()

    closed = "mercado cerrado" in lower
    source_date = None
    m_date = re.search(
        r"\b(\d{1,2}) de (enero|febrero|marzo|abril|mayo|junio|"
        r"julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre)"
        r" de (\d{4})\b", lower
    )
    if m_date:
        try:
            source_date = datetime(
                int(m_date.group(3)), MONTHS[m_date.group(2)), int(m_date.group(1))
            ).date()
        except ValueError:
            pass

    m_time = re.search(r"actualizado a las\s+(\d{1,2}):(\d{2})", lower)
    update_time = m_time.group(0).split()[-1] if m_time else None
    freshness_ok = source_date == now.date()
    if m_time:
        age = (now.hour * 60 + now.minute) - (int(m_time.group(1)) * 60 + int(m_time.group(2)))
        freshness_ok = freshness_ok and -10 <= age <= 75
    else:
        freshness_ok = False

    offers = []
    for tr in soup.select("table tr"):
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) < 3:
            continue
        vendor = cells[0].get_text(" ", strip=True)
        raw_sell = cells[2].get_text(" ", strip=True)
        m = re.search(r"\b[345]\.\d{3,4}\b", raw_sell)
        sell = number(m.group(0)) if m else None
        if sell and vendor and "casa de cambio" not in vendor.lower():
            offers.append((sell, vendor))

    # Respaldo si el sitio cambia su tabla: utiliza su cartel "MEJOR VENTA AHORA".
    if not offers:
        banner = re.search(
            r"mejor venta ahora\s+(?:s/\s*)?([345]\.\d{3,4})\s+"
            r"(.{2,65}?)\s*[·|]\s*(?:ahora|hace|actualizado)",
            text, re.I
        )
        if banner:
            sell = number(banner.group(1))
            if sell:
                offers.append((sell, banner.group(2).strip()))

    if not offers:
        raise ValueError("La fuente no publicó una cotización venta reconocible.")

    sell, vendor = min(offers, key=lambda pair: pair[0])
    return {
        "venta": str(sell),
        "casa": vendor,
        "actualizado": update_time or "no indicado",
        "dia": str(source_date) if source_date else "no indicado",
        "mercado_cerrado": closed,
        "vigente": freshness_ok and not closed,
        "fuente": "ElDólar (comparador de casas de cambio online)",
        "enlace": COMPARE_URL,
    }


def fetch_quote(now: datetime | None = None) -> dict:
    response = requests.get(
        SOURCE_URL,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ObservadorTC/1.0)"},
        timeout=20,
    )
    response.raise_for_status()
    return quote_from_html(response.text, now=now)


def format_quote(quote: dict, alert: bool = False) -> str:
    rate = Decimal(quote["venta"])
    header = "🚨 <b>¡DÓLAR EN TU PRECIO!</b>" if alert else "💱 <b>TIPO DE CAMBIO DEL DÓLAR</b>"
    lines = [
        header,
        f"💵 <b>Venta: S/ {rate:.3f} por US$ 1</b>",
        f"🎯 Tu objetivo: <b>S/ {THRESHOLD:.2f} o menos</b>",
        f"🏦 Casa de cambio: <b>{quote['casa']}</b>",
        f"🕒 Cotización: {quote['dia']} {quote['actualizado']} (Lima)",
    ]
    if not quote["vigente"]:
        lines.append("⚠️ Mercado cerrado o cotización no verificada como reciente.")
    lines += [
        f"🔎 <a href=\"{quote['enlace']}\">Comparar y verificar antes de cambiar</a>",
        "ℹ️ Precio referencial: puede variar al confirmar tu operación.",
    ]
    return "\n".join(lines)


def check_and_alert(root: Path, now: datetime | None = None) -> int:
    now = now or datetime.now(LIMA)
    state_path = root / "data" / "dolar_alert_state.json"
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("Dólar: falta TELEGRAM_BOT_TOKEN.")
        return 0
    subscribers = load_subscribers(root / "data" / "telegram_subscribers.enc", token)
    optouts = load_subscribers(root / "data" / "dolar_optout.enc", token)
    recipients = subscribers - optouts
    if not recipients:
        print("Dólar: no hay destinatarios activos.")
        return 0

    quote = fetch_quote(now)
    if not quote["vigente"]:
        print("Dólar: la fuente está cerrada o no tiene dato reciente. No se envía alerta.")
        return 0

    rate = Decimal(quote["venta"])
    state = load_json(state_path, {})
    if rate > THRESHOLD:
        if state.get("below"):
            state_path.write_text(
                '{"below": false, "last_alert_rate": null, "last_alert_date": null}\n',
                encoding="utf-8",
            )
        print(f"Dólar: venta S/ {rate:.3f}; aún sobre el objetivo S/ {THRESHOLD:.3f}.")
        return 0

    last_rate = Decimal(str(state.get("last_alert_rate") or "99"))
    last_date = str(state.get("last_alert_date") or "")
    # Alertar al cruzar el umbral; si permanece bajo, como mucho una vez al día,
    # o antes si mejora al menos S/ 0.01 desde la última alerta.
    should_alert = (
        not state.get("below")
        or last_date != now.date().isoformat()
        or last_rate - rate >= Decimal("0.010")
    )
    if not should_alert:
        print(f"Dólar: venta S/ {rate:.3f}; ya se avisó esta condición.")
        return 0

    delivered = 0
    for chat_id in sorted(recipients):
        if send_telegram(token, chat_id, format_quote(quote, alert=True)):
            delivered += 1
    if delivered:
        import json
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps({
                "below": True,
                "last_alert_rate": str(rate),
                "last_alert_date": now.date().isoformat(),
                "last_vendor": quote["casa"],
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(f"Dólar: tasa S/ {rate:.3f}; alertas entregadas: {delivered}.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(check_and_alert(Path(__file__).resolve().parents[1]))
    except (requests.RequestException, ValueError) as exc:
        print(f"Dólar: no se pudo verificar la tasa: {exc}")
        raise SystemExit(1)
