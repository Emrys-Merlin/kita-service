import json
import logging
from collections.abc import Callable
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import Path

import httpx
import pytest
from fakes import tiny_jpeg

from kita_service.telegram import BotApiClient, FakeTelegramClient, TelegramError

TOKEN = "123456:SECRET-token_value"
CHAT = "987654321"

Handler = Callable[[httpx.Request], httpx.Response]


def ok(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def client_with(handler: Handler, requests: list[httpx.Request]) -> BotApiClient:
    def record(request: httpx.Request) -> httpx.Response:
        request.read()
        requests.append(request)
        return handler(request)

    return BotApiClient(TOKEN, transport=httpx.MockTransport(record))


def form(request: httpx.Request) -> dict[str, tuple[str | None, bytes]]:
    """The multipart fields of `request`: name -> (filename, bytes)."""
    content_type = request.headers["content-type"]
    message = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + request.content
    )
    fields = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        assert isinstance(name, str)
        assert isinstance(payload, bytes)
        fields[name] = (part.get_filename(), payload)
    return fields


def text(fields: dict[str, tuple[str | None, bytes]], name: str) -> str:
    return fields[name][1].decode()


@pytest.fixture
def pages(tmp_path: Path) -> list[Path]:
    paths = []
    for i in range(1, 4):
        path = tmp_path / f"page-{i}.jpg"
        path.write_bytes(tiny_jpeg(i, i))
        paths.append(path)
    return paths


def test_send_media_group(pages: list[Path]) -> None:
    requests: list[httpx.Request] = []
    client = client_with(
        lambda _: ok([{"message_id": 7}, {"message_id": 8}, {"message_id": 9}]), requests
    )
    assert client.send_media_group(CHAT, pages, "Neuer Plan – KW 50") == [7, 8, 9]
    (request,) = requests
    assert request.method == "POST"
    assert request.url.host == "api.telegram.org"
    assert request.url.path == f"/bot{TOKEN}/sendMediaGroup"
    fields = form(request)
    assert text(fields, "chat_id") == CHAT
    assert json.loads(text(fields, "media")) == [
        {"type": "photo", "media": "attach://photo0", "caption": "Neuer Plan – KW 50"},
        {"type": "photo", "media": "attach://photo1"},
        {"type": "photo", "media": "attach://photo2"},
    ]
    for i, page in enumerate(pages):
        assert fields[f"photo{i}"] == (page.name, page.read_bytes())


def test_send_media_group_without_caption(pages: list[Path]) -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok([{"message_id": 1}, {"message_id": 2}]), requests)
    client.send_media_group(CHAT, pages[:2])
    media = json.loads(text(form(requests[0]), "media"))
    assert all("caption" not in item for item in media)


def test_send_photo(pages: list[Path]) -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok({"message_id": 42}), requests)
    assert client.send_photo(CHAT, pages[0], "Plan") == 42
    assert requests[0].url.path == f"/bot{TOKEN}/sendPhoto"
    fields = form(requests[0])
    assert text(fields, "chat_id") == CHAT
    assert text(fields, "caption") == "Plan"
    assert fields["photo"] == ("page-1.jpg", pages[0].read_bytes())


def test_send_document(tmp_path: Path) -> None:
    pdf = tmp_path / "KW50.pdf"
    pdf.write_bytes(b"%PDF-1.4 data")
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok({"message_id": 5}), requests)
    assert client.send_document(CHAT, pdf) == 5
    assert requests[0].url.path == f"/bot{TOKEN}/sendDocument"
    fields = form(requests[0])
    assert fields["document"] == ("KW50.pdf", b"%PDF-1.4 data")
    assert "caption" not in fields


def test_send_message() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok({"message_id": 3}), requests)
    assert client.send_message(CHAT, "Hallo") == 3
    assert requests[0].url.path == f"/bot{TOKEN}/sendMessage"
    assert dict(httpx.QueryParams(requests[0].content.decode())) == {
        "chat_id": CHAT,
        "text": "Hallo",
    }


def test_send_message_reply_to() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok({"message_id": 4}), requests)
    assert client.send_message(CHAT, "Fehler", reply_to=17) == 4
    fields = dict(httpx.QueryParams(requests[0].content.decode()))
    assert json.loads(fields["reply_parameters"]) == {
        "message_id": 17,
        "allow_sending_without_reply": True,
    }
    fake = FakeTelegramClient()
    fake.send_message(CHAT, "Fehler", reply_to=17)
    assert fake.calls[0].reply_to == 17


def test_error_parsing(pages: list[Path]) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests: retry after 17",
                "parameters": {"retry_after": 17},
            },
        )

    client = client_with(handler, [])
    with pytest.raises(TelegramError) as e:
        client.send_media_group(CHAT, pages)
    assert e.value.method == "sendMediaGroup"
    assert e.value.error_code == 429
    assert e.value.retry_after == 17
    assert e.value.description == "Too Many Requests: retry after 17"
    assert str(e.value) == (
        "telegram sendMediaGroup failed 429: Too Many Requests: retry after 17 (retry after 17 s)"
    )


def test_error_without_parameters(pages: list[Path]) -> None:
    body = {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}
    client = client_with(lambda _: httpx.Response(400, json=body), [])
    with pytest.raises(TelegramError, match=r"sendPhoto failed 400: Bad Request: chat not found$"):
        client.send_photo(CHAT, pages[0])


def test_not_a_bot_api_response(pages: list[Path]) -> None:
    client = client_with(lambda _: httpx.Response(502, text="<html>Bad Gateway</html>"), [])
    with pytest.raises(TelegramError, match="HTTP 502, not a Bot API response") as e:
        client.send_photo(CHAT, pages[0])
    assert e.value.error_code == 502


def test_unexpected_result(pages: list[Path]) -> None:
    client = client_with(lambda _: ok({"no": "id"}), [])
    with pytest.raises(TelegramError, match="no message_id"):
        client.send_photo(CHAT, pages[0])
    client = client_with(lambda _: ok({"message_id": 1}), [])
    with pytest.raises(TelegramError, match="not a list"):
        client.send_media_group(CHAT, pages)


def test_token_never_leaks(pages: list[Path], caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    def connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    responses: list[Handler] = [
        lambda _: ok({"message_id": 1}),
        lambda _: httpx.Response(
            401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
        ),
        lambda _: httpx.Response(500, text="oops"),
        connect_error,
    ]
    errors: list[TelegramError] = []
    for handler in responses:
        client = client_with(handler, [])
        try:
            client.send_photo(CHAT, pages[0])
        except TelegramError as e:
            errors.append(e)
    assert len(errors) == 3
    assert "cannot reach" in str(errors[-1])
    for error in errors:
        assert TOKEN not in str(error)
        assert TOKEN not in repr(error)
        assert error.__cause__ is None
        assert error.__context__ is None or error.__suppress_context__
    for record in caplog.records:
        assert TOKEN not in record.getMessage()
    assert TOKEN not in repr(client_with(responses[0], []))


def test_http_loggers_quiet() -> None:
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    BotApiClient(TOKEN, transport=httpx.MockTransport(lambda _: ok(None)))
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


def test_fake_client_records(pages: list[Path]) -> None:
    fake = FakeTelegramClient(first_id=10)
    assert fake.send_media_group(CHAT, pages, "c") == [10, 11, 12]
    assert fake.send_photo(CHAT, pages[0]) == 13
    assert fake.send_message(CHAT, "hi") == 14
    assert [c.method for c in fake.calls] == ["sendMediaGroup", "sendPhoto", "sendMessage"]
    assert fake.calls[0].files == tuple(pages)
    assert fake.calls[2].text == "hi"
    fake.fail_on, fake.error = "sendDocument", TelegramError("sendDocument", "boom")
    with pytest.raises(TelegramError):
        fake.send_document(CHAT, pages[0])
    assert len(fake.calls) == 3
