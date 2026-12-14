import json
import logging
from collections.abc import Callable
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import Path

import httpx
import pytest
from fakes import tiny_jpeg

from kita_service.telegram import (
    BotApiClient,
    Document,
    Entity,
    FakeTelegramClient,
    TelegramError,
    parse_update,
)
from kita_service.telegram.client import POLL_MARGIN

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


def test_send_photo_with_button(pages: list[Path]) -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok({"message_id": 43}), requests)
    assert client.send_photo(CHAT, pages[0], "Neue Datei", [("Ohne Notiz", "nonote:7")]) == 43
    fields = form(requests[0])
    assert text(fields, "caption") == "Neue Datei"
    assert json.loads(text(fields, "reply_markup")) == {
        "inline_keyboard": [[{"text": "Ohne Notiz", "callback_data": "nonote:7"}]]
    }
    # Without buttons, no keyboard at all.
    client.send_photo(CHAT, pages[0], "Plan")
    assert "reply_markup" not in form(requests[1])


def test_answer_callback_query() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok(True), requests)
    client.answer_callback_query("query-1", "Wird ohne Notiz gesendet.")
    client.answer_callback_query("query-2")
    assert requests[0].url.path == f"/bot{TOKEN}/answerCallbackQuery"
    assert dict(httpx.QueryParams(requests[0].content.decode())) == {
        "callback_query_id": "query-1",
        "text": "Wird ohne Notiz gesendet.",
    }
    assert dict(httpx.QueryParams(requests[1].content.decode())) == {"callback_query_id": "query-2"}


def test_edit_message_reply_markup_removes_the_buttons() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok({"message_id": 43}), requests)
    client.remove_buttons(CHAT, 43)
    assert requests[0].url.path == f"/bot{TOKEN}/editMessageReplyMarkup"
    fields = dict(httpx.QueryParams(requests[0].content.decode()))
    assert (fields["chat_id"], fields["message_id"]) == (CHAT, "43")
    assert json.loads(fields["reply_markup"]) == {"inline_keyboard": []}


def test_callback_errors_name_the_method() -> None:
    body = {"ok": False, "error_code": 400, "description": "Bad Request: query is too old"}
    client = client_with(lambda _: httpx.Response(400, json=body), [])
    with pytest.raises(TelegramError, match=r"answerCallbackQuery failed 400: .*too old$"):
        client.answer_callback_query("query-1")
    with pytest.raises(TelegramError, match=r"editMessageReplyMarkup failed 400"):
        client.remove_buttons(CHAT, 1)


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
    assert fake.send_photo(CHAT, pages[0], "q", [("Ohne Notiz", "nonote:1")]) == 15
    fake.answer_callback_query("query-1", "ok")
    fake.remove_buttons(CHAT, 15)
    assert fake.calls[3].buttons == (("Ohne Notiz", "nonote:1"),)
    assert (fake.calls[4].method, fake.calls[4].callback_query_id, fake.calls[4].text) == (
        "answerCallbackQuery",
        "query-1",
        "ok",
    )
    assert (fake.calls[5].method, fake.calls[5].message_ids) == ("editMessageReplyMarkup", (15,))
    assert fake.send_message(CHAT, "next") == 16  # the two calls took no message id


# --- receiving -----------------------------------------------------------------------------------

UPDATE = {
    "update_id": 501,
    "message": {
        "message_id": 9,
        "chat": {"id": int(CHAT), "type": "private"},
        "from": {"id": int(CHAT), "is_bot": False},
        "caption": "/ingest Sommerfest",
        "caption_entities": [{"type": "bot_command", "offset": 0, "length": 7}],
        "document": {
            "file_id": "BQAC-file",
            "file_name": "Wochenplan.pdf",
            "mime_type": "application/pdf",
            "file_size": 1234,
        },
    },
}


def test_get_updates() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok([UPDATE, "junk", {"no": "id"}]), requests)
    (update,) = client.get_updates(501, 50)
    (request,) = requests
    assert request.url.path == f"/bot{TOKEN}/getUpdates"
    assert dict(httpx.QueryParams(request.content.decode())) == {
        "offset": "501",
        "timeout": "50",
        "allowed_updates": '["message"]',
    }
    # The HTTP timeout outlasts the long poll.
    assert request.extensions["timeout"]["read"] == 50 + POLL_MARGIN
    assert update.update_id == 501
    assert update.kind == "message"
    assert update.chat_id == CHAT
    message = update.message
    assert message is not None
    assert message.text == "/ingest Sommerfest"
    assert message.entities == (Entity("bot_command", 0, 7),)
    assert message.document == Document("BQAC-file", "Wochenplan.pdf", "application/pdf", 1234)


def test_get_updates_first_poll_and_more_kinds() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok([]), requests)
    assert client.get_updates(None, 5, ["message", "callback_query"]) == []
    fields = dict(httpx.QueryParams(requests[0].content.decode()))
    assert "offset" not in fields
    assert json.loads(fields["allowed_updates"]) == ["message", "callback_query"]


def test_get_updates_unexpected_result() -> None:
    client = client_with(lambda _: ok({"not": "a list"}), [])
    with pytest.raises(TelegramError, match="not a list of updates"):
        client.get_updates(None, 1)


def test_download_file(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getFile"):
            return ok({"file_id": "BQAC-file", "file_path": "documents/file_7.pdf"})
        return httpx.Response(200, content=b"%PDF-1.4 downloaded")

    client = client_with(handler, requests)
    dest = tmp_path / "Wochenplan.pdf"
    assert client.download_file("BQAC-file", dest) == dest
    assert dest.read_bytes() == b"%PDF-1.4 downloaded"
    assert not (tmp_path / "Wochenplan.pdf.part").exists()
    get_file, download = requests
    assert get_file.url.path == f"/bot{TOKEN}/getFile"
    assert dict(httpx.QueryParams(get_file.content.decode())) == {"file_id": "BQAC-file"}
    assert download.method == "GET"
    assert download.url.path == f"/file/bot{TOKEN}/documents/file_7.pdf"


def test_download_file_errors(tmp_path: Path) -> None:
    dest = tmp_path / "plan.pdf"
    no_path = client_with(lambda _: ok({"file_id": "f"}), [])
    with pytest.raises(TelegramError, match=r"getFile failed: no file_path"):
        no_path.download_file("f", dest)

    def not_found(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getFile"):
            return ok({"file_path": "documents/x.pdf"})
        return httpx.Response(404, text="Not Found")

    with pytest.raises(TelegramError, match=r"^telegram download failed 404: HTTP 404$"):
        client_with(not_found, []).download_file("f", dest)
    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []


def test_set_my_commands() -> None:
    requests: list[httpx.Request] = []
    client = client_with(lambda _: ok(True), requests)
    client.set_my_commands([("ingest", "PDF hochladen"), ("help", "Kurze Anleitung")])
    assert requests[0].url.path == f"/bot{TOKEN}/setMyCommands"
    fields = dict(httpx.QueryParams(requests[0].content.decode()))
    assert json.loads(fields["commands"]) == [
        {"command": "ingest", "description": "PDF hochladen"},
        {"command": "help", "description": "Kurze Anleitung"},
    ]


def test_token_never_leaks_when_receiving(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """getUpdates, getFile, the file download and setMyCommands: no token in any error or log
    record, also when httpx's own message carries the URL."""
    caplog.set_level(logging.DEBUG)

    def connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    def download_fails(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getFile"):
            return ok({"file_path": "documents/x.pdf"})
        raise httpx.ReadTimeout(f"timed out reading {request.url}", request=request)

    unauthorized = httpx.Response(
        401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
    )
    calls: list[Callable[[BotApiClient], object]] = [
        lambda c: c.get_updates(1, 50),
        lambda c: c.download_file("f", tmp_path / "x.pdf"),
        lambda c: c.set_my_commands([("help", "Hilfe")]),
    ]
    errors: list[TelegramError] = []
    for handler in (connect_error, lambda _: unauthorized):
        for call in calls:
            with pytest.raises(TelegramError) as e:
                call(client_with(handler, []))
            errors.append(e.value)
    with pytest.raises(TelegramError) as e:
        client_with(download_fails, []).download_file("f", tmp_path / "x.pdf")
    errors.append(e.value)
    assert "timed out reading" in str(errors[-1])
    assert "cannot reach" in str(errors[0])
    for error in errors:
        assert TOKEN not in str(error)
        assert TOKEN not in repr(error)
        assert error.__cause__ is None
        assert error.__context__ is None or error.__suppress_context__
    for record in caplog.records:
        assert TOKEN not in record.getMessage()


def test_fake_client_receives(tmp_path: Path) -> None:
    fake = FakeTelegramClient()
    first = parse_update(UPDATE)
    second = parse_update({**UPDATE, "update_id": 502})
    assert first is not None
    assert second is not None
    fake.updates = [first, second]
    fake.poll_errors = [TelegramError("getUpdates", "down")]
    with pytest.raises(TelegramError):
        fake.get_updates(None, 1)
    assert fake.get_updates(None, 1) == [first, second]
    assert fake.get_updates(502, 1) == [second]  # acknowledged the first
    assert fake.updates == [second]
    assert [poll[0] for poll in fake.polls] == [None, None, 502]
    fake.files["f"] = b"%PDF"
    assert fake.download_file("f", tmp_path / "a.pdf").read_bytes() == b"%PDF"
    fake.set_my_commands([("help", "Hilfe")])
    assert fake.commands == [("help", "Hilfe")]
    assert fake.calls == []
