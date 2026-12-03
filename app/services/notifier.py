"""Tell the shop about each order or quote the site records (POST /orders/submit).

Two optional channels, each switched on by its environment variables (see .env.example):
- WhatsApp through CallMeBot (free, personal use: it can only write to the number that
  registered the API key, i.e. the shop's own phone);
- Telegram through a bot (free, official API).

Sent in the background after the order is saved: a channel that is down or misconfigured is
logged and never makes the customer's order fail.
"""

import logging
import re

import httpx

from app.core.config import Settings, get_settings
from app.models.order import Order, OrderKind

logger = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(10.0)
CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"
TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"


def _money(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ") + " FCFA"


def customer_whatsapp(phone: str) -> str | None:
    """wa.me link to the customer, from a number typed freely (+237 6…, 6…, 00237…).
    Same rule as the site's customerWhatsApp (Gestion > Commandes)."""
    digits = re.sub(r"\D", "", phone)
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 9:
        digits = "237" + digits
    return f"https://wa.me/{digits}" if len(digits) >= 11 else None


def build_message(order: Order) -> str:
    """The text the shop receives: who, where, what, how much, and a link to reply."""
    title = "Nouvelle demande de devis" if order.kind == OrderKind.QUOTE else "Nouvelle commande"
    lines = [f"🛒 {title} n° {order.id}", f"{order.customer_name} · {order.phone}"]
    place = " - ".join(part for part in (order.area, order.address) if part)
    if place:
        lines.append(f"Livraison : {place}")
    details = [
        f"Créneau : {order.slot}" if order.slot else "",
        f"Paiement : {order.payment}" if order.payment else "",
    ]
    if any(details):
        lines.append(" · ".join(part for part in details if part))
    if order.items:
        lines.append("")
        for item in order.items:
            price = _money(item.line_total) if item.unit_price else "prix sur demande"
            lines.append(f"- {item.quantity} x {item.product.name} : {price}")
        total = f"Total articles : {_money(order.total)}"
        if order.delivery_fee is not None:
            total += f" + livraison {_money(order.delivery_fee)}"
        lines.append(total)
    if order.notes:
        lines.extend(["", f"Note : {order.notes}"])
    link = customer_whatsapp(order.phone)
    if link:
        lines.extend(["", f"Répondre au client : {link}"])
    return "\n".join(lines)


async def _send_callmebot(client: httpx.AsyncClient, settings: Settings, text: str) -> None:
    assert settings.callmebot_phone and settings.callmebot_apikey
    response = await client.get(
        CALLMEBOT_URL,
        params={
            "phone": settings.callmebot_phone,
            "text": text,
            "apikey": settings.callmebot_apikey.get_secret_value(),
        },
    )
    response.raise_for_status()


async def _send_telegram(client: httpx.AsyncClient, settings: Settings, text: str) -> None:
    assert settings.telegram_bot_token and settings.telegram_chat_id
    url = TELEGRAM_URL.format(token=settings.telegram_bot_token.get_secret_value())
    response = await client.post(
        url,
        json={
            "chat_id": settings.telegram_chat_id,
            "text": text,
            "disable_web_page_preview": True,
        },
    )
    response.raise_for_status()


async def notify_new_order(order: Order) -> None:
    """Send the order to every configured channel; failures are only logged."""
    settings = get_settings()
    senders = []
    if settings.callmebot_phone and settings.callmebot_apikey:
        senders.append(("CallMeBot", _send_callmebot))
    if settings.telegram_bot_token and settings.telegram_chat_id:
        senders.append(("Telegram", _send_telegram))
    if not senders:
        return
    text = build_message(order)
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        for name, send in senders:
            try:
                await send(client, settings, text)
            except Exception as exc:
                # The URL holds the API key or bot token: log only the error's type and status
                status = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning(
                    "Order %s: %s notification failed (%s%s)",
                    order.id,
                    name,
                    type(exc).__name__,
                    f", HTTP {status}" if status else "",
                )
