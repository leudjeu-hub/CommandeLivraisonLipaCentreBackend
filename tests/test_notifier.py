import httpx
import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from app.services import notifier
from tests.test_orders import SUBMIT, _create_product


@pytest.fixture
def channels(monkeypatch: pytest.MonkeyPatch):
    """Both channels configured; every outgoing request is recorded instead of sent."""
    monkeypatch.setenv("CALLMEBOT_PHONE", "237690000001")
    monkeypatch.setenv("CALLMEBOT_APIKEY", "secret-key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    get_settings.cache_clear()
    sent: list[httpx.Request] = []
    status = {"code": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status["code"], json={})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        notifier.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    yield sent, status
    get_settings.cache_clear()


async def test_submit_notifies_the_shop(
    client: AsyncClient, anon_client: AsyncClient, channels
) -> None:
    sent, _ = channels
    pen = await _create_product(client, "Stylo", 500, 10)
    client.headers.pop("Authorization")
    response = await anon_client.post(
        "/orders/submit", json={**SUBMIT, "items": [{"product_id": pen, "quantity": 3}]}
    )
    assert response.status_code == 201
    order_id = response.json()["id"]

    assert [r.url.host for r in sent] == ["api.callmebot.com", "api.telegram.org"]
    whatsapp = sent[0].url.params
    assert whatsapp["phone"] == "237690000001"
    assert whatsapp["apikey"] == "secret-key"
    text = whatsapp["text"]
    assert f"Nouvelle commande n° {order_id}" in text
    assert "Awa · +237 690 00 00 00" in text
    assert "Livraison : Bastos - Près de l'ambassade" in text
    assert "- 3 x Stylo : 1 500 FCFA" in text
    assert "Total articles : 1 500 FCFA + livraison 1 000 FCFA" in text
    assert "https://wa.me/237690000000" in text
    assert sent[1].url.path == "/bot123:token/sendMessage"
    assert b'"chat_id":"42"' in sent[1].content.replace(b" ", b"")


async def test_quote_says_so(anon_client: AsyncClient, channels) -> None:
    sent, _ = channels
    response = await anon_client.post("/orders/submit", json={**SUBMIT, "kind": "quote"})
    assert response.status_code == 201
    assert "Nouvelle demande de devis" in sent[0].url.params["text"]


async def test_failed_notification_keeps_the_order(
    anon_client: AsyncClient,
    channels,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent, status = channels
    status["code"] = 500
    # On the PostgreSQL job, Alembic's fileConfig (migrate.main in conftest) disables loggers
    # created before it, this one included
    monkeypatch.setattr(notifier.logger, "disabled", False)
    response = await anon_client.post("/orders/submit", json={**SUBMIT, "kind": "quote"})
    assert response.status_code == 201
    # One channel failing does not stop the other
    assert len(sent) == 2
    assert "notification failed" in caplog.text
    assert "secret-key" not in caplog.text
    assert "123:token" not in caplog.text


async def test_nothing_sent_without_configuration(anon_client: AsyncClient, monkeypatch) -> None:
    get_settings.cache_clear()

    def fail(**kw):
        raise AssertionError("no channel is configured")

    monkeypatch.setattr(notifier.httpx, "AsyncClient", fail)
    response = await anon_client.post("/orders/submit", json={**SUBMIT, "kind": "quote"})
    assert response.status_code == 201


def test_customer_whatsapp_link() -> None:
    assert notifier.customer_whatsapp("690 00 00 00") == "https://wa.me/237690000000"
    assert notifier.customer_whatsapp("00237 690000000") == "https://wa.me/237690000000"
    assert notifier.customer_whatsapp("12") is None
