"""The last gate: no configured key leaves in any response.

Adapters redact their own errors (evidence/sources) and answers are scrubbed
as they are built. This catches whatever else could quote an error: an older
endpoint, a share page, a tool's reply. It replaces the exact configured
secret values in text responses, so it cannot touch anything else.
"""
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from utils.redact import HIDDEN, _secrets

_TEXTUAL = (b"json", b"text/", b"javascript", b"xml")


class KeyScrubMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        held = {"start": None, "chunks": []}

        async def gate(message: Message) -> None:
            if message["type"] == "http.response.start":
                kind = next((v.lower() for k, v in message.get("headers", []) if k.lower() == b"content-type"), b"")
                if any(t in kind for t in _TEXTUAL) and b"event-stream" not in kind:
                    held["start"] = message          # wait for the body
                    return
            elif message["type"] == "http.response.body" and held["start"] is not None:
                held["chunks"].append(message.get("body", b""))
                if message.get("more_body"):
                    return
                body = b"".join(held["chunks"])
                for value in _secrets():
                    body = body.replace(value.encode(), HIDDEN.encode())
                start = held["start"]
                headers = [(k, v) for k, v in start.get("headers", []) if k.lower() != b"content-length"]
                if any(k.lower() == b"content-length" for k, _ in start.get("headers", [])):
                    headers.append((b"content-length", str(len(body)).encode()))
                await send({**start, "headers": headers})
                await send({"type": "http.response.body", "body": body})
                held["start"] = None
                return
            await send(message)

        await self.app(scope, receive, gate)
