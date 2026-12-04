from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import requests

from telegram_utils import (
    format_listing,
    load_json,
    load_sent_state,
    load_subscribers,
    save_sent_state,
    save_subscribers,
    send_telegram,
    top_listings,
)


def send_current_offers(
    root: Path,
    token: str,
    chat_id: str,
    header: str,
    only_unseen: bool = False,
) -> None:
    payload = load_json(root / "data" / "latest.json", {})
    sent_path = root / "data" / "telegram_sent.enc"
    sent_state = load_sent_state(sent_path, token)
    seen_by_chat = sent_state.setdefault(chat_id, set())

    # Pedimos más candidatos para que /nuevas pueda saltarse los ya enviados
    # y aun así devolver hasta 5 resultados útiles.
    items = top_listings(payload, limit=30)
    if only_unseen:
        items = [item for item in items if str(item.get("id") or "") not in seen_by_chat]
    items = items[:5]

    if not items:
        if only_unseen:
            send_telegram(token, chat_id, "✅ No tienes ofertas nuevas pendientes entre las mejores oportunidades actuales.")
        else:
            send_telegram(token, chat_id, "No encontré oportunidades que superen el filtro actual.")
        return

    send_telegram(token, chat_id, header)
    changed = False
    for item in items:
        item_id = str(item.get("id") or "")
        already_sent = bool(item_id and item_id in seen_by_chat)
        if send_telegram(token, chat_id, format_listing(item, already_sent=already_sent)):
            if item_id and item_id not in seen_by_chat:
                seen_by_chat.add(item_id)
                changed = True

    if changed:
        save_sent_state(sent_path, token, sent_state)


def fresh_search(root: Path) -> bool:
    try:
        subprocess.run([sys.executable, str(root / "src" / "buscador.py")], cwd=root, check=True)
        subprocess.run([sys.executable, str(root / "src" / "postfilter.py")], cwd=root, check=True)
        return True
    except subprocess.CalledProcessError as exc:
        print(f"Telegram: la búsqueda bajo demanda falló: {exc}")
        return False


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("Telegram: falta TELEGRAM_BOT_TOKEN.")
        return 0

    state_path = root / "data" / "telegram_update_state.json"
    subscribers_path = root / "data" / "telegram_subscribers.enc"
    state = load_json(state_path, {"last_update_id": 0})
    last_update_id = int(state.get("last_update_id") or 0)
    subscribers = load_subscribers(subscribers_path, token)
    dolar_optout_path = root / "data" / "dolar_optout.enc"
    dolar_optouts = load_subscribers(dolar_optout_path, token)
    dolar_optouts_changed = False
    inmuebles_optout_path = root / "data" / "inmuebles_optout.enc"
    inmuebles_optouts = load_subscribers(inmuebles_optout_path, token)
    inmuebles_optouts_changed = False

    response = requests.get(
        f"https://api.telegram.org/bot{token}/getUpdates",
        params={"offset": last_update_id + 1, "limit": 100, "timeout": 0},
        timeout=20,
    )
    response.raise_for_status()
    updates = response.json().get("result", [])
    if not updates:
        print("Telegram: no hay comandos nuevos.")
        return 0

    searched_now = False
    subscribers_changed = False
    max_update_id = last_update_id

    for update in updates:
        update_id = int(update.get("update_id") or 0)
        max_update_id = max(max_update_id, update_id)
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") != "private":
            continue

        chat_id_raw = chat.get("id")
        text = str(message.get("text") or "").strip()
        if chat_id_raw is None or not text:
            continue
        chat_id = str(chat_id_raw)
        first = text.split()[0].lower()
        command = first.split("@", 1)[0]

        if command == "/stop" or command == "/salir":
            if chat_id in subscribers:
                subscribers.remove(chat_id)
                subscribers_changed = True
            send_telegram(token, chat_id, "🔕 Dejaste de recibir alertas. Puedes volver con /start.")
            continue

        if command in {"/start", "/ofertas", "/nuevas", "/buscar", "/ayuda", "/dolar", "/dolar_on", "/solo_dolar", "/inmuebles_off", "/inmuebles_on"} or text.lower() in {"hola", "ayuda"}:
            if chat_id not in subscribers:
                subscribers.add(chat_id)
                subscribers_changed = True

        if command in {"/solo_dolar", "/inmuebles_off"} or (
            command == "/start" and len(text.split()) > 1
            and text.split()[1].lower() == "solo_dolar"
        ):
            if chat_id not in inmuebles_optouts:
                inmuebles_optouts.add(chat_id)
                inmuebles_optouts_changed = True
            if chat_id in dolar_optouts:
                dolar_optouts.remove(chat_id)
                dolar_optouts_changed = True
            send_telegram(
                token, chat_id,
                "💵 <b>Listo, solo alertas del dólar.</b>\n"
                "🔕 No recibirás más ofertas inmobiliarias automáticas.\n"
                "🔔 Te avisaré cuando TuCambista o Dollar House vendan a "
                "S/ 3.38 o menos.\n\n"
                "Puedes consultar con /dolar y volver a activar inmuebles con /inmuebles_on.",
            )
        elif command == "/inmuebles_on":
            if chat_id in inmuebles_optouts:
                inmuebles_optouts.remove(chat_id)
                inmuebles_optouts_changed = True
            send_telegram(
                token, chat_id,
                "🏠 Alertas inmobiliarias reactivadas. Seguirás recibiendo las del dólar también.",
            )
        elif command == "/start":
            send_telegram(
                token,
                chat_id,
                "✅ <b>Bot activado</b>\n"
                "Puedes recibir alertas de propiedades y del dólar.\n\n"
                "Comandos:\n"
                "/nuevas - muestra solo ofertas que todavía no te envié\n"
                "/ofertas - muestra las mejores ofertas actuales, incluso repetidas\n"
                "/buscar - hace una búsqueda nueva ahora\n"
                "/dolar - consultar precio venta actual\n"
                "/solo_dolar - recibir solo alertas del dólar\n"
                "/inmuebles_on - reactivar las ofertas inmobiliarias\n"
                "/dolar_off - pausar alertas de dólar\n"
                "/dolar_on - reactivar alertas de dólar\n"
                "/ayuda - muestra los comandos\n"
                "/stop - deja de recibir alertas",
            )
            if chat_id not in inmuebles_optouts:
                send_current_offers(root, token, chat_id, "📋 <b>Mejores oportunidades actuales</b>")
        elif command == "/nuevas":
            send_current_offers(
                root,
                token,
                chat_id,
                "🆕 <b>Ofertas que todavía no te había enviado</b>",
                only_unseen=True,
            )
        elif command == "/ofertas":
            send_current_offers(
                root,
                token,
                chat_id,
                "📋 <b>Mejores oportunidades actuales</b>\n"
                "🆕 = no te la había enviado · 🔁 = ya te la envié antes",
            )
        elif command == "/buscar":
            send_telegram(
                token,
                chat_id,
                "🔎 Haré una búsqueda nueva en Urbania y Adondevivir. Puede tardar un par de minutos.",
            )
            if not searched_now:
                searched_now = fresh_search(root)
            if searched_now:
                send_current_offers(
                    root,
                    token,
                    chat_id,
                    "✅ <b>Búsqueda nueva terminada</b>\n"
                    "Te marco cuáles ya te había enviado y cuáles son nuevas para ti.",
                )
            else:
                send_telegram(token, chat_id, "⚠️ No pude completar la búsqueda nueva. Prueba nuevamente más tarde.")
        elif command == "/dolar":
            try:
                from monitor_dolar import fetch_quote, format_quote
                quote = fetch_quote()
                send_telegram(token, chat_id, format_quote(quote))
            except (requests.RequestException, ValueError) as exc:
                print(f"Telegram: consulta del dólar falló: {exc}")
                send_telegram(token, chat_id, "⚠️ No pude verificar el tipo de cambio venta ahora. Prueba más tarde.")
        elif command == "/dolar_off":
            if chat_id not in dolar_optouts:
                dolar_optouts.add(chat_id)
                dolar_optouts_changed = True
            send_telegram(token, chat_id, "🔕 Alertas del dólar desactivadas. Usa /dolar_on para volver.")
        elif command == "/dolar_on":
            if chat_id in dolar_optouts:
                dolar_optouts.remove(chat_id)
                dolar_optouts_changed = True
            send_telegram(token, chat_id, "🔔 Te avisaré si TuCambista o Dollar House ofrecen dólares a S/ 3.38 o menos (venta), según cuantoestaeldolar.pe.")
        elif command == "/ayuda" or text.lower() in {"hola", "ayuda"}:
            send_telegram(
                token,
                chat_id,
                "🤖 <b>Comandos disponibles</b>\n"
                "/nuevas - mostrar solo ofertas que aún no te envié\n"
                "/ofertas - reenviar las 5 mejores ofertas actuales y marcar repetidas\n"
                "/buscar - buscar propiedades nuevamente ahora\n"
                "/dolar - consultar el tipo de cambio venta\n"
                "/solo_dolar - recibir solo alertas del dólar\n"
                "/inmuebles_on - volver a recibir alertas inmobiliarias\n"
                "/dolar_off - pausar avisos del dólar\n"
                "/dolar_on - reactivar avisos del dólar\n"
                "/stop - dejar de recibir alertas",
            )
        else:
            send_telegram(token, chat_id, "No reconozco ese comando. Usa /ayuda.")

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        '{"last_update_id": ' + str(max_update_id) + '}\n',
        encoding="utf-8",
    )
    if subscribers_changed or not subscribers_path.exists():
        save_subscribers(subscribers_path, token, subscribers)
    if dolar_optouts_changed:
        save_subscribers(dolar_optout_path, token, dolar_optouts)
    if inmuebles_optouts_changed:
        save_subscribers(inmuebles_optout_path, token, inmuebles_optouts)

    print(
        f"Telegram: procesados {len(updates)} update(s); "
        f"suscriptores activos: {len(subscribers)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
