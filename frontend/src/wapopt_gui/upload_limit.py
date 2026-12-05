"""Bound upload requests before NiceGUI parses or copies their files."""

import re

from python_multipart import MultipartParser
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from starlette.datastructures import Headers
from starlette.formparsers import MultiPartException
from starlette.responses import PlainTextResponse
from starlette.routing import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_FILE_SIZE = 1_000_000
MAX_MULTIPART_OVERHEAD = 64 * 1024
MAX_REQUEST_SIZE = MAX_FILE_SIZE + MAX_MULTIPART_OVERHEAD
UPLOAD_PATH = re.compile(r"/_nicegui/client/[^/]+/upload/[^/]+")


class UploadTooLarge(MultiPartException):
    def __init__(self) -> None:
        super().__init__("Upload exceeds the allowed size or file count.")


class MultipartCounter:
    """Count file bytes without retaining the file or trusting client headers."""

    def __init__(self, boundary: bytes) -> None:
        self.file_size = 0
        self.files = 0
        self.is_file = False
        self.header_name = bytearray()
        self.header_value = bytearray()
        self.disposition = b""
        self.parser = MultipartParser(boundary, {
            "on_part_begin": self.part_begin,
            "on_header_field": self.header_field,
            "on_header_value": self.header_value_data,
            "on_header_end": self.header_end,
            "on_headers_finished": self.headers_finished,
            "on_part_data": self.part_data,
        })

    def part_begin(self) -> None:
        self.is_file = False
        self.disposition = b""

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self.header_name.extend(data[start:end])
        if len(self.header_name) > MAX_MULTIPART_OVERHEAD:
            raise UploadTooLarge()

    def header_value_data(self, data: bytes, start: int, end: int) -> None:
        self.header_value.extend(data[start:end])
        if len(self.header_value) > MAX_MULTIPART_OVERHEAD:
            raise UploadTooLarge()

    def header_end(self) -> None:
        if self.header_name.lower() == b"content-disposition":
            self.disposition = bytes(self.header_value)
        self.header_name.clear()
        self.header_value.clear()

    def headers_finished(self) -> None:
        _, options = parse_options_header(self.disposition)
        self.is_file = b"filename" in options
        if self.is_file:
            self.files += 1
            if self.files > 1:
                raise UploadTooLarge()

    def part_data(self, data: bytes, start: int, end: int) -> None:
        if self.is_file:
            self.file_size += end - start
            if self.file_size > MAX_FILE_SIZE:
                raise UploadTooLarge()


class UploadLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] != "http" or scope["method"] != "POST"
                or not UPLOAD_PATH.fullmatch(get_route_path(scope))):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_type, options = parse_options_header(headers.get("content-type", ""))
        boundary = options.get(b"boundary")
        counter = (MultipartCounter(boundary)
                   if content_type == b"multipart/form-data" and boundary else None)
        total = 0
        exceeded = False

        async def limited_receive() -> Message:
            nonlocal total, exceeded, counter
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                total += len(body)
                try:
                    if total > MAX_REQUEST_SIZE:
                        raise UploadTooLarge()
                    if counter:
                        try:
                            counter.parser.write(body)
                        except FormParserError:
                            # Leave malformed input to Starlette's multipart parser.
                            counter = None
                        if counter and total - counter.file_size > MAX_MULTIPART_OVERHEAD:
                            raise UploadTooLarge()
                except UploadTooLarge:
                    exceeded = True
                    raise
            return message

        async def limited_send(message: Message) -> None:
            if exceeded and message["type"] == "http.response.start":
                message = {**message, "status": 413}
            await send(message)

        try:
            await self.app(scope, limited_receive, limited_send)
        except UploadTooLarge:
            await PlainTextResponse("Upload exceeds the allowed size.", status_code=413)(
                scope, receive, send)
