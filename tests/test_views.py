import json
from http import HTTPStatus
from typing import Any

import pytest
from django.http import HttpResponse
from django.test import AsyncRequestFactory, RequestFactory

from modernrpc import RpcServer
from modernrpc.exceptions import RPC_PARSE_ERROR, RPCInvalidRequest
from tests.helpers import (
    extract_jsonrpc_fault_data,
    extract_jsonrpc_success_result,
    extract_xmlrpc_fault_data,
    extract_xmlrpc_success_result,
)


class TestNonRpcResponses:
    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    @pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "DELETE", "PATCH", "PUT"])
    def test_invalid_method(self, rf: RequestFactory, server: RpcServer, method: str) -> None:
        response = server.view(rf.generic(method, "/rpc"))

        assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED

    def test_redirection(self, rf: RequestFactory, server: RpcServer) -> None:
        server.redirect_get_request_target = "/foo"

        response = server.view(rf.get("/rpc"))

        assert response.status_code == HTTPStatus.MOVED_PERMANENTLY
        assert response.headers["Location"] == "/foo"

    def test_no_content_type(self, rf: RequestFactory, server: RpcServer) -> None:
        response = server.view(rf.post("/rpc", data="Hello World!!", content_type=""))

        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.content == (
            b"Unable to handle your request, the Content-Type header is mandatory to allow server to "
            b"determine which handler can interpret your request."
        )

    def test_invalid_content_type(self, rf: RequestFactory, server: RpcServer) -> None:
        response = server.view(rf.post("/rpc", data="Hello World!!", content_type="text/html"))

        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.content == b"Unable to handle your request, unsupported Content-Type text/html."


class TestNonRpcResponsesAsync:
    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    @pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "DELETE", "PATCH", "PUT"])
    async def test_invalid_method(self, async_rf: AsyncRequestFactory, server: RpcServer, method: str):
        response = await server.async_view(async_rf.generic(method, "/rpc"))

        assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED

    async def test_redirection(self, async_rf: AsyncRequestFactory, server: RpcServer):
        server.redirect_get_request_target = "/foo"

        response = await server.async_view(async_rf.get("/rpc"))

        assert response.status_code == HTTPStatus.MOVED_PERMANENTLY
        assert response.headers["Location"] == "/foo"

    async def test_no_content_type(self, async_rf: AsyncRequestFactory, server: RpcServer):
        response = await server.async_view(async_rf.post("/rpc", data="Hello World!!", content_type=""))

        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.content == (
            b"Unable to handle your request, the Content-Type header is mandatory to allow server to "
            b"determine which handler can interpret your request."
        )

    async def test_invalid_content_type(self, async_rf: AsyncRequestFactory, server: RpcServer):
        response = await server.async_view(async_rf.post("/rpc", data="Hello World!!", content_type="text/html"))

        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.content == b"Unable to handle your request, unsupported Content-Type text/html."


MALFORMED_JSONRPC_PAYLOADS = [
    pytest.param('"just a string"', id="string_root"),
    pytest.param("[]", id="empty_batch"),
    pytest.param('{"jsonrpc": "2.0", "method": {}, "id": 1}', id="dict_method_name"),
    pytest.param('{"jsonrpc": "2.0", "method": ["a"], "id": 1}', id="list_method_name"),
]


class TestMalformedJsonRpcRequests:
    """Malformed JSON-RPC payloads must produce a proper "Invalid request" error response, never an HTTP 500"""

    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    @pytest.mark.parametrize("payload", MALFORMED_JSONRPC_PAYLOADS)
    def test_invalid_request_error_response(self, rf: RequestFactory, server: RpcServer, payload: Any) -> None:
        response = server.view(rf.post("/rpc", data=payload, content_type="application/json"))

        assert response.status_code == HTTPStatus.OK
        result = json.loads(response.content)
        assert result["error"]["code"] == -32600
        assert "Invalid request" in result["error"]["message"]


class TestMalformedJsonRpcRequestsAsync:
    """Malformed JSON-RPC payloads must produce a proper "Invalid request" error response, never an HTTP 500"""

    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    @pytest.mark.parametrize("payload", MALFORMED_JSONRPC_PAYLOADS)
    async def test_invalid_request_error_response(self, async_rf: AsyncRequestFactory, server: RpcServer, payload: Any):
        response = await server.async_view(async_rf.post("/rpc", data=payload, content_type="application/json"))

        assert response.status_code == HTTPStatus.OK
        result = json.loads(response.content)
        assert result["error"]["code"] == -32600
        assert "Invalid request" in result["error"]["message"]


MIXED_BATCH_PAYLOAD = json.dumps(
    [
        {"jsonrpc": "2.0", "id": 1, "method": "system.listMethods"},
        1,
        {"jsonrpc": "2.0", "id": 2},
        {"jsonrpc": "2.0", "method": "system.listMethods"},
        {"jsonrpc": "2.0", "id": 3, "method": "system.methodHelp", "params": ["system.listMethods"]},
    ]
)


def check_mixed_batch_response(response: HttpResponse) -> None:
    """Each invalid item gets its own Invalid Request error with a null id, valid items are executed normally"""
    assert response.status_code == HTTPStatus.OK
    results = json.loads(response.content)
    assert isinstance(results, list)
    # 5 items in the batch, 1 is a notification
    assert len(results) == 4

    assert results[0]["id"] == 1
    assert "system.listMethods" in results[0]["result"]

    for invalid in results[1:3]:
        assert invalid["id"] is None
        assert invalid["error"]["code"] == -32600
        assert invalid["error"]["message"].startswith("Invalid request:")

    assert results[3]["id"] == 3
    assert results[3]["result"] == "Returns a list of all procedures exposed by the server"


class TestJsonRpcBatchWithInvalidItems:
    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    def test_sync_view(self, rf: RequestFactory, server: RpcServer) -> None:
        response = server.view(rf.post("/rpc", data=MIXED_BATCH_PAYLOAD, content_type="application/json"))
        check_mixed_batch_response(response)

    async def test_async_view(self, async_rf: AsyncRequestFactory, server: RpcServer) -> None:
        response = await server.async_view(
            async_rf.post("/rpc", data=MIXED_BATCH_PAYLOAD, content_type="application/json")
        )
        check_mixed_batch_response(response)

    def test_invalid_items_go_through_error_handler(self, rf: RequestFactory) -> None:
        handled: list[BaseException] = []
        server = RpcServer(error_handler=lambda exc, _ctx: handled.append(exc))

        server.view(rf.post("/rpc", data=MIXED_BATCH_PAYLOAD, content_type="application/json"))

        assert len(handled) == 2
        assert all(isinstance(exc, RPCInvalidRequest) for exc in handled)


# Strings containing characters encoded as a single byte in legacy Windows code pages. Such bytes are not valid
# UTF-8 sequences. Note: "ń" is not part of cp1252, it is encoded with cp1250 (Central European) instead.
NON_UTF8_STRINGS = [
    pytest.param("Ñandú", "cp1252", id="N_tilde_upper-cp1252"),
    pytest.param("España", "cp1252", id="n_tilde_lower-cp1252"),
    pytest.param("Gdańsk", "cp1250", id="n_acute-cp1250"),
]


def build_jsonrpc_payload(value: str, encoding: str, method: str = "system.methodHelp") -> bytes:
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": [value]},
        ensure_ascii=False,
    )
    return payload.encode(encoding)


def build_xmlrpc_payload(value: str, encoding: str, method: str = "system.methodHelp") -> bytes:
    payload = (
        "<?xml version='1.0'?>"
        "<methodCall>"
        f"<methodName>{method}</methodName>"
        f"<params><param><value><string>{value}</string></value></param></params>"
        "</methodCall>"
    )
    return payload.encode(encoding)


class TestNonUtf8EncodedRequests:
    """
    A request body encoded in cp1252 (or another legacy code page), sent without any "charset" attribute in
    Content-Type header, can't be decoded with the default encoding (utf-8). Server must return a proper RPC error
    response, never an HTTP 500.
    """

    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    @pytest.mark.parametrize(("value", "encoding"), NON_UTF8_STRINGS)
    def test_jsonrpc(self, rf: RequestFactory, server: RpcServer, value: str, encoding: str) -> None:
        request = rf.post("/rpc", data=build_jsonrpc_payload(value, encoding), content_type="application/json")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert 'cannot be parsed as "utf-8" data' in message
        # Without a charset in Content-Type, the client can't know which encoding was assumed
        assert "the default server value is used: utf-8." in message

    @pytest.mark.parametrize(("value", "encoding"), NON_UTF8_STRINGS)
    def test_xmlrpc(self, rf: RequestFactory, server: RpcServer, value: str, encoding: str) -> None:
        request = rf.post("/rpc", data=build_xmlrpc_payload(value, encoding), content_type="text/xml")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_xmlrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert 'cannot be parsed as "utf-8" data' in message
        assert "the default server value is used: utf-8." in message


class TestNonUtf8EncodedRequestsAsync:
    """
    Asynchronous version of TestNonUtf8EncodedRequests.
    """

    @pytest.fixture
    def server(self) -> RpcServer:
        return RpcServer()

    @pytest.mark.parametrize(("value", "encoding"), NON_UTF8_STRINGS)
    async def test_jsonrpc(self, async_rf: AsyncRequestFactory, server: RpcServer, value: str, encoding: str) -> None:
        request = async_rf.post("/rpc", data=build_jsonrpc_payload(value, encoding), content_type="application/json")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert 'cannot be parsed as "utf-8" data' in message
        assert "the default server value is used: utf-8." in message

    @pytest.mark.parametrize(("value", "encoding"), NON_UTF8_STRINGS)
    async def test_xmlrpc(self, async_rf: AsyncRequestFactory, server: RpcServer, value: str, encoding: str) -> None:
        request = async_rf.post("/rpc", data=build_xmlrpc_payload(value, encoding), content_type="text/xml")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_xmlrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert 'cannot be parsed as "utf-8" data' in message
        assert "the default server value is used: utf-8." in message


# (value, encoding): the payload is encoded with "encoding", and the same charset is declared in Content-Type
MATCHING_CHARSETS = [
    *NON_UTF8_STRINGS,
    pytest.param("España", "iso-8859-1", id="n_tilde_lower-iso-8859-1"),
    pytest.param("Gdańsk", "utf-8", id="n_acute-utf-8"),
    pytest.param("Łódź", "utf-16", id="l_stroke-utf-16"),
]

# (value, payload_encoding, declared_charset): the payload is encoded with "payload_encoding" but "declared_charset"
# is set in Content-Type. All these combinations produce bytes that can't be decoded with the declared charset.
MISMATCHING_CHARSETS = [
    pytest.param("España", "cp1252", "utf-8", id="cp1252-declared-as-utf-8"),
    pytest.param("Gdańsk", "cp1250", "utf-8", id="cp1250-declared-as-utf-8"),
    pytest.param("Gdańsk", "utf-8", "ascii", id="utf-8-declared-as-ascii"),
    # "Ł" is encoded as C5 81 in UTF-8, and 0x81 is undefined in cp1252
    pytest.param("Łódź", "utf-8", "cp1252", id="utf-8-declared-as-cp1252"),
]


def charset_request(factory: RequestFactory | AsyncRequestFactory, body: bytes, content_type: str) -> Any:
    # RequestFactory.post() re-encodes the given bytes when Content-Type holds a charset other than utf-8.
    # generic() sends the body untouched, which is required to simulate a client sending mismatching data.
    return factory.generic("POST", "/rpc", data=body, content_type=content_type)


class TestRequestsWithDeclaredCharset:
    """
    When the client declares a charset in the Content-Type header, the server must use it to decode the request body.
    If the body can't be decoded with the declared charset, a proper RPC parse error must be returned.
    """

    @pytest.fixture
    def server(self) -> RpcServer:
        server = RpcServer()

        @server.register_procedure
        def echo(value: str) -> str:
            return value

        return server

    @pytest.mark.parametrize(("value", "encoding"), MATCHING_CHARSETS)
    def test_jsonrpc_matching_charset(self, rf: RequestFactory, server: RpcServer, value: str, encoding: str) -> None:
        body = build_jsonrpc_payload(value, encoding, method="echo")
        request = charset_request(rf, body, f"application/json; charset={encoding}")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_jsonrpc_success_result(response) == value

    @pytest.mark.parametrize(("value", "encoding"), MATCHING_CHARSETS)
    def test_xmlrpc_matching_charset(self, rf: RequestFactory, server: RpcServer, value: str, encoding: str) -> None:
        body = build_xmlrpc_payload(value, encoding, method="echo")
        request = charset_request(rf, body, f"text/xml; charset={encoding}")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_xmlrpc_success_result(response) == value

    @pytest.mark.parametrize(("value", "payload_encoding", "declared_charset"), MISMATCHING_CHARSETS)
    def test_jsonrpc_mismatching_charset(
        self, rf: RequestFactory, server: RpcServer, value: str, payload_encoding: str, declared_charset: str
    ) -> None:
        body = build_jsonrpc_payload(value, payload_encoding, method="echo")
        request = charset_request(rf, body, f"application/json; charset={declared_charset}")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert f'cannot be parsed as "{declared_charset}" data' in message
        assert "charset directive" in message
        assert "default server value" not in message

    @pytest.mark.parametrize(("value", "payload_encoding", "declared_charset"), MISMATCHING_CHARSETS)
    def test_xmlrpc_mismatching_charset(
        self, rf: RequestFactory, server: RpcServer, value: str, payload_encoding: str, declared_charset: str
    ) -> None:
        body = build_xmlrpc_payload(value, payload_encoding, method="echo")
        request = charset_request(rf, body, f"text/xml; charset={declared_charset}")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_xmlrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert f'cannot be parsed as "{declared_charset}" data' in message
        assert "charset directive" in message
        assert "default server value" not in message

    def test_unknown_charset_falls_back_to_default(self, rf: RequestFactory, server: RpcServer) -> None:
        """Django ignores an unknown charset, so the server default encoding is used and reported in the error."""
        body = build_jsonrpc_payload("España", "cp1252", method="echo")
        request = charset_request(rf, body, "application/json; charset=not-a-charset")

        response = server.view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert "the default server value is used: utf-8." in message


class TestRequestsWithDeclaredCharsetAsync:
    """
    Asynchronous version of TestRequestsWithDeclaredCharset.
    """

    @pytest.fixture
    def server(self) -> RpcServer:
        server = RpcServer()

        @server.register_procedure
        def echo(value: str) -> str:
            return value

        return server

    @pytest.mark.parametrize(("value", "encoding"), MATCHING_CHARSETS)
    async def test_jsonrpc_matching_charset(
        self, async_rf: AsyncRequestFactory, server: RpcServer, value: str, encoding: str
    ) -> None:
        body = build_jsonrpc_payload(value, encoding, method="echo")
        request = charset_request(async_rf, body, f"application/json; charset={encoding}")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_jsonrpc_success_result(response) == value

    @pytest.mark.parametrize(("value", "encoding"), MATCHING_CHARSETS)
    async def test_xmlrpc_matching_charset(
        self, async_rf: AsyncRequestFactory, server: RpcServer, value: str, encoding: str
    ) -> None:
        body = build_xmlrpc_payload(value, encoding, method="echo")
        request = charset_request(async_rf, body, f"text/xml; charset={encoding}")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_xmlrpc_success_result(response) == value

    @pytest.mark.parametrize(("value", "payload_encoding", "declared_charset"), MISMATCHING_CHARSETS)
    async def test_jsonrpc_mismatching_charset(
        self,
        async_rf: AsyncRequestFactory,
        server: RpcServer,
        value: str,
        payload_encoding: str,
        declared_charset: str,
    ) -> None:
        body = build_jsonrpc_payload(value, payload_encoding, method="echo")
        request = charset_request(async_rf, body, f"application/json; charset={declared_charset}")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert f'cannot be parsed as "{declared_charset}" data' in message
        assert "charset directive" in message
        assert "default server value" not in message

    @pytest.mark.parametrize(("value", "payload_encoding", "declared_charset"), MISMATCHING_CHARSETS)
    async def test_xmlrpc_mismatching_charset(
        self,
        async_rf: AsyncRequestFactory,
        server: RpcServer,
        value: str,
        payload_encoding: str,
        declared_charset: str,
    ) -> None:
        body = build_xmlrpc_payload(value, payload_encoding, method="echo")
        request = charset_request(async_rf, body, f"text/xml; charset={declared_charset}")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_xmlrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert f'cannot be parsed as "{declared_charset}" data' in message
        assert "charset directive" in message
        assert "default server value" not in message
