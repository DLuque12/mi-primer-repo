from __future__ import annotations

import html as html_lib
import json
import os
import re
import unicodedata
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from telegram_utils import load_json, load_subscribers, send_telegram

SOURCE_URL = "https://cuantoestaeldolar.pe/"
COMPARE_URL = "https://cuantoestaeldolar.pe/cambio-de-dolar-online"
LIMA = ZoneInfo("America/Lima")
THRESHOLD = Decimal(os.getenv("USD_BUY_THRESHOLD", "3.380"))
MAX_QUOTE_AGE_MIN = 120
VENDORS = {
    "dollarhouse": "Dollar House",
    "tucambista": "TuCambista",
}


def canonical(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in text.lower() if not unicodedata.combining(c)))


def parse_rate(text: str) -> Decimal | None:
    """Una tasa en soles por dólar, nunca montos ni cambios porcentuales."""
    text = text.strip().replace(",", ".")
    match = re.search(r"(?<!\d)([234]\.\d{3,4})(?!\d)", text)
    if not match:
        return None
    try:
        price = Decimal(match.group(1))
    except (InvalidOperation, ValueError):
        return None
    return price if Decimal("2.50") < price < Decimal("5.00") else None


def parse_update_time(text: str) -> datetime | None:
    m = re.search(r"(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2})", text)
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%d/%m/%Y %H:%M").replace(tzinfo=LIMA)
    except ValueError:
        return None


def quote_from_html(html_text: str, now: datetime | None = None) -> dict:
    """Extrae exclusivamente VENTA de TuCambista y Dollar House, con fecha por proveedor.

    Los encabezados y columnas se comprueban para no invertir compra/venta.
    """
    now = now or datetime.now(LIMA)
    soup = BeautifulSoup(html_text, "html.parser")
    offers: dict[str, dict] = {}
    table_found = False

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        for i, row in enumerate(rows):
            cells = row.find_all(["th", "td"], recursive=False)
            header = [canonical(x.get_text(" ", strip=True)) for x in cells]
            has_header = (
                len(header) >= 4
                and "casadecambio" in header[0]
                and "compra" in header[1]
                and "venta" in header[2]
                and "actualizado" in header[3]
            )
            if not has_header:
                continue
            table_found = True
            for listing_row in rows[i + 1 :]:
                row_cells = listing_row.find_all(["th", "td"], recursive=False)
                if len(row_cells) < 4:
                    continue
                name_key = canonical(row_cells[0].get_text(" ", strip=True))
                if name_key not in VENDORS:
                    continue
                sell = parse_rate(row_cells[2].get_text(" ", strip=True))
                seen_at = parse_update_time(row_cells[3].get_text(" ", strip=True))
                if sell is None or seen_at is None:
                    continue
                age = (now - seen_at).total_seconds() / 60
                is_fresh = -10 <= age <= MAX_QUOTE_AGE_MIN
                name = VENDORS[name_key]
                offers[name_key] = {
                    "nombre": name,
                    "venta": str(sell),
                    "actualizado": seen_at.strftime("%d/%m/%Y %H:%M"),
                    "vigente": is_fresh,
                }
            break

    if not table_found:
        raise ValueError("No se encontró la tabla de compra/venta de cuantoestaeldolar.pe.")
    if not offers:
        raise ValueError("No se encontraron precios de venta con fecha de TuCambista ni Dollar House.")

    # Una casa con dato reciente tiene prioridad frente a cualquier tasa obsoleta.
    fresh = [offer for offer in offers.values() if offer["vigente"]]
    candidates = fresh or list(offers.values())
    best = min(candidates, key=lambda x: (Decimal(x["venta"]), x["nombre"]))

    return {
        "venta": best["venta"],
        "casa": best["nombre"],
        "actualizado": best["actualizado"],
        "vigente": bool(fresh),
        "cotizaciones": [offers[key] for key in ("dollarhouse", "tucambista") if key in offers],
        "fuente": "Cuánto Está el Dólar",
        "enlace": COMPARE_URL,
    }


def fetch_quote(now: datetime | None = None) -> dict:
    response = requests.get(
        SOURCE_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
            "Accept-Language": "es-PE,es;q=0.9",
            "Cache-Control": "no-cache",
        },
        timeout=25,
    )
    response.raise_for_status()
    return quote_from_html(response.text, now=now)


def format_quote(quote: dict, alert: bool = False) -> str:
    rate = Decimal(quote["venta"])
    header = "🚨 <b>¡DÓLAR EN TU PRECIO!</b>" if alert else "💱 <b>TIPO DE CAMBIO — TUS CASAS DE CONFIANZA</b>"
    lines = [
        header,
        f"🎯 Tu meta para comprar: <b>S/ {THRESHOLD:.2f} o menos</b>",
    ]
    for vendor in quote.get("cotizaciones", []):
        name = html_lib.escape(str(vendor["nombre"]))
        price = Decimal(vendor["venta"])
        status = "✅ reciente" if vendor["vigente"] else "⚠️ antigua"
        lines.append(f"🏦 <b>{name}</b> · VENTA S/ {price:.3f} · {status}")
        lines.append(f"   🕒 {html_lib.escape(vendor['actualizado'])} (Lima)")
    if alert:
        lines.append(
            f"🎉 <b>{html_lib.escape(quote['casa'])} vende a S/ {rate:.3f} por US$ 1.</b>"
        )
    if not quote["vigente"]:
        lines.append("⚠️ No hay cotizaciones recientes; no se generan alertas con estos precios.")
    lines.extend([
        f'🔎 <a href="{html_lib.escape(quote["enlace"], quote=True)}">Verificar en Cuánto Está el Dólar</a>',
        "ℹ️ Confirma el precio final en la web oficial de la casa antes de cambiar.",
    ])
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
        print("Dólar: cotizaciones de proveedores confiables desactualizadas; no se alerta.")
        return 0

    rate = Decimal(quote["venta"])
    state = load_json(state_path, {})
    if rate > THRESHOLD:
        if state.get("below"):
            state_path.write_text(
                json.dumps({"below": False, "last_alert_rate": None,
                            "last_alert_date": None, "source": SOURCE_URL}) + "\n",
                encoding="utf-8",
            )
        print(f"Dólar: mejor venta en tus casas S/ {rate:.3f}; objetivo S/ {THRESHOLD:.3f}.")
        return 0

    last_rate = Decimal(str(state.get("last_alert_rate") or "99"))
    last_date = str(state.get("last_alert_date") or "")
    should_alert = (
        not state.get("below")
        or state.get("source") != SOURCE_URL
        or last_date != now.date().isoformat()
        or last_rate - rate >= Decimal("0.010")
        or (state.get("last_vendor") != quote["casa"])
    )
    if not should_alert:
        print(f"Dólar: mejor venta S/ {rate:.3f}, ya avisada.")
        return 0

    delivered = 0
    for chat_id in sorted(recipients):
        if send_telegram(token, chat_id, format_quote(quote, alert=True)):
            delivered += 1

    if delivered:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps({
                "below": True,
                "last_alert_rate": str(rate),
                "last_alert_date": now.date().isoformat(),
                "last_vendor": quote["casa"],
                "source": SOURCE_URL,
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(f"Dólar: mejor venta S/ {rate:.3f}; mensajes enviados {delivered}.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(check_and_alert(Path(__file__).resolve().parents[1]))
    except (requests.RequestException, ValueError) as exc:
        print(f"Dólar: error al verificar fuente de confianza: {exc}")
        raise SystemExit(1)
