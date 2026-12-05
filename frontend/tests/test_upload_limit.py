import asyncio
import json
import tempfile

import pytest
from nicegui import ui
from nicegui.testing import user_simulation
from starlette.middleware import Middleware

from wapopt_gui import app, texts
from wapopt_gui.state.presets import network_preset
from wapopt_gui.upload_limit import MAX_FILE_SIZE, MAX_MULTIPART_OVERHEAD, UploadLimitMiddleware


def multipart(data, name="settings.json"):
    return (
        b'--test-boundary\r\nContent-Disposition: form-data; name="file"; filename="'
        + name.encode()
        + b'"\r\nContent-Type: application/json\r\n\r\n'
        + data
        + b"\r\n--test-boundary--\r\n"
    )


async def request(path, chunks, headers=None, method="POST"):
    messages = []
    received = 0
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "headers": headers or [],
        "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8080),
    }

    async def receive():
        nonlocal received
        if received == len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[received]
        received += 1
        return {"type": "http.request", "body": chunk, "more_body": received < len(chunks)}

    async def send(message):
        messages.append(message)

    await app.nicegui_app(scope, receive, send)
    return messages, received


def install_limit():
    # NiceGUI's user_simulation clears registered middleware during setup.
    app.nicegui_app.middleware_stack = None
    app.nicegui_app.user_middleware.append(Middleware(UploadLimitMiddleware))


def chunks(body, size=8192):
    return [body[i:i + size] for i in range(0, len(body), size)]


HEADERS = [(b"content-type", b"multipart/form-data; boundary=test-boundary")]


def upload_path(user, label):
    upload = next(e for e in user.client.elements.values()
                  if isinstance(e, ui.upload) and e.props.get("label") == label)
    return f"/_nicegui/client/{user.client.id}/upload/{upload.id}"


def test_oversized_chunked_upload_is_rejected_before_full_read(tmp_path, monkeypatch):
    created = []
    original = tempfile.SpooledTemporaryFile

    def tracked_file(*args, **kwargs):
        kwargs["dir"] = tmp_path
        kwargs["max_size"] = 1024
        file = original(*args, **kwargs)
        created.append(file)
        return file

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", tracked_file)

    async def scenario():
        async with user_simulation(app.index) as user:
            await user.open("/")
            install_limit()
            path = upload_path(user, texts.UI["load"])
            body = multipart(b"x" * 2_000_000)
            body_chunks = chunks(body)
            messages, received = await request(path, body_chunks, HEADERS)
            assert messages[0]["status"] == 413
            assert received < len(body_chunks)
            assert created and all(file.closed for file in created)

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["file", "multiple", "overhead"])
def test_precise_limits_with_content_length(kind):
    async def scenario():
        async with user_simulation(app.index) as user:
            await user.open("/")
            install_limit()
            path = upload_path(user, texts.UI["load"])
            if kind == "file":
                body = multipart(b"x" * (MAX_FILE_SIZE + 1))
            elif kind == "multiple":
                first = multipart(b"{}")
                body = first[:-len(b"--test-boundary--\r\n")] + multipart(b"{}")
            else:
                body = (b'--test-boundary\r\nContent-Disposition: form-data; name="note"\r\n\r\n'
                        + b"a" * MAX_MULTIPART_OVERHEAD + b"\r\n" + multipart(b"{}"))
            headers = HEADERS + [(b"content-length", str(len(body)).encode())]
            messages, _ = await request(path, chunks(body, 3071), headers)
            assert messages[0]["status"] == 413, messages

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["json", "csv"])
def test_exactly_one_megabyte_valid_upload(kind):
    async def scenario():
        async with user_simulation(app.index) as user:
            await user.open("/")
            if kind == "csv":
                user.find(texts.PAGES[1]).click()
                user.find(texts.UI["placement"]).click()
                user.find(texts.UI["file"]).click()
                await user.should_see(texts.UI["upload_csv"])
                data = b"id,x_m,y_m\none,1,1\n"
                data += b"\n" * (MAX_FILE_SIZE - len(data))
                label, name = texts.UI["upload_csv"], "points.csv"
            else:
                data = json.dumps(network_preset("small").to_dict()).encode()
                data += b" " * (MAX_FILE_SIZE - len(data))
                label, name = texts.UI["load"], "settings.json"
            install_limit()
            messages, _ = await request(upload_path(user, label), chunks(multipart(data, name)), HEADERS)
            assert messages[0]["status"] == 200
            if kind == "csv":
                await user.should_see("Kandydaci AP: 1", retries=100)
            else:
                for _ in range(100):
                    if user.client._wapopt_wizard.form.area.width_m == 60:
                        break
                    await asyncio.sleep(0.05)
                assert user.client._wapopt_wizard.form.area.width_m == 60
                assert not any("zbyt duży" in str(message) for message in user.notify.messages)

    asyncio.run(scenario())


def test_noncanonical_element_id_is_still_limited():
    async def scenario():
        async with user_simulation(app.index) as user:
            await user.open("/")
            install_limit()
            path = upload_path(user, texts.UI["load"])
            prefix, element_id = path.rsplit("/", 1)
            body = multipart(b"x" * (MAX_FILE_SIZE + 1))
            messages, _ = await request(f"{prefix}/+{element_id}", chunks(body), HEADERS)
            assert messages[0]["status"] == 413

    asyncio.run(scenario())


def test_other_http_and_websocket_pass_through():
    async def scenario():
        calls = []

        async def downstream(scope, receive, send):
            calls.append((scope["type"], await receive()))

        async def receive():
            return {"type": "http.request", "body": b"x" * (MAX_FILE_SIZE + 100_000)}

        async def send(message):
            raise AssertionError(message)

        middleware = UploadLimitMiddleware(downstream)
        for scope in (
            {"type": "http", "method": "POST", "path": "/other", "root_path": ""},
            {"type": "http", "method": "GET", "path": "/_nicegui/client/a/upload/1", "root_path": ""},
            {"type": "websocket", "path": "/_nicegui/client/a/upload/1"},
        ):
            await middleware(scope, receive, send)
        assert len(calls) == 3

    asyncio.run(scenario())
