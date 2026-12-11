import asyncio
import json
import random
from http import HTTPStatus
from typing import TYPE_CHECKING, cast

import pytest

from modernrpc import RpcServer
from modernrpc.exceptions import RPC_INTERNAL_ERROR, RPC_INVALID_PARAMS, RPC_METHOD_NOT_FOUND, RPC_PARSE_ERROR
from tests.helpers import JsonRpcBatchRF, JsonRpcRF, extract_jsonrpc_fault_data, extract_jsonrpc_success_result

if TYPE_CHECKING:
    from unittest.mock import Mock


@pytest.mark.usefixtures("all_json_deserializers", "all_json_serializers")
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
class TestJsonRpcAsyncView:
    async def test_standard_call(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name=method_name, params=["bar", 42])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_jsonrpc_success_result(response) == "foo='bar' bar=42"
        cast("Mock", server.on_error).assert_not_called()

    async def test_notification_call(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name=method_name, params=["bar", 42], is_notif=True)

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.NO_CONTENT
        assert response.content == b""
        cast("Mock", server.on_error).assert_not_called()

    async def test_procedure_exception(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name=method_name, params=["bar", -2])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_INTERNAL_ERROR
        assert message == "Internal error"
        cast("Mock", server.on_error).assert_called_once()

    async def test_notification_exception(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name=method_name, params=["bar", -2], is_notif=True)

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.NO_CONTENT
        assert response.content == b""
        cast("Mock", server.on_error).assert_called_once()

    async def test_invalid_json_payload_request(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name=method_name, params=["bar", 11])
        request._body = request.body.replace(b'"', b"**")  # ruff: ignore[SLF001]

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_PARSE_ERROR
        assert "Parse error, unable to read the request:" in message
        cast("Mock", server.on_error).assert_called_once()

    async def test_invalid_params(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name=method_name, params=["bar", "baz", -111])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_INVALID_PARAMS
        assert message == "Invalid parameters: too many positional arguments"
        cast("Mock", server.on_error).assert_called_once()

    async def test_invalid_result(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_unserializable_result_procedure" if asynchronous else "unserializable_result_procedure"
        request = jsonrpc_rf(method_name=method_name, params=[], req_id=33)

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_INTERNAL_ERROR
        assert message == "Internal error"
        cast("Mock", server.on_error).assert_called_once()

    async def test_system_list_methods(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        request = jsonrpc_rf(method_name="system.listMethods")

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_jsonrpc_success_result(response) == [
            "system.listMethods",
            "system.methodSignature",
            "system.methodHelp",
            "system.multicall",
            "simple_procedure",
            "unserializable_result_procedure",
            "async_simple_procedure",
            "async_unserializable_result_procedure",
            "async_cancelled_procedure",
        ]
        cast("Mock", server.on_error).assert_not_called()

    async def test_system_method_signature(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name="system.methodSignature", params=[method_name])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        assert extract_jsonrpc_success_result(response) == [["undef", "str", "int"]]
        cast("Mock", server.on_error).assert_not_called()

    async def test_system_method_help(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_rf(method_name="system.methodHelp", params=[method_name])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        assert (
            extract_jsonrpc_success_result(response)
            == "Return a simple string when the given 'bar' is positive, raise ValueError when it is negative"
        )
        cast("Mock", server.on_error).assert_not_called()

    async def test_system_method_signature_invalid_arg(
        self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool
    ):
        request = jsonrpc_rf(method_name="system.methodSignature", params=["non_existant_method"])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_METHOD_NOT_FOUND
        assert message == 'Method not found: "non_existant_method"'
        cast("Mock", server.on_error).assert_called_once()

    async def test_system_method_help_invalid_arg(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        request = jsonrpc_rf(method_name="system.methodHelp", params=["non_existant_method"])

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_METHOD_NOT_FOUND
        assert message == 'Method not found: "non_existant_method"'
        cast("Mock", server.on_error).assert_called_once()

    async def test_system_multicall_unavailable(self, jsonrpc_rf: JsonRpcRF, server: RpcServer, asynchronous: bool):
        mc_params = [
            [
                {"methodName": "simple_procedure", "params": ("xxx", 20)},
                {"methodName": "simple_procedure", "params": ("yyy", -20)},
            ]
        ]
        request = jsonrpc_rf(method_name="system.multicall", params=mc_params)

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        code, message = extract_jsonrpc_fault_data(response)
        assert code == RPC_METHOD_NOT_FOUND
        assert message == 'Method not found: "system.multicall"'
        cast("Mock", server.on_error).assert_called_once()


@pytest.mark.usefixtures("all_json_deserializers", "all_json_serializers")
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
class TestJsonRpcAsyncBatch:
    async def test_jsonrpc_batch_basics(self, jsonrpc_batch_rf: JsonRpcBatchRF, server: RpcServer, asynchronous: bool):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_batch_rf(
            requests=[(method_name, (chr(i), random.randint(-8, 12)), False) for i in range(97, 123)]
        )

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        data = json.loads(response.content)
        assert isinstance(data, list)
        assert len(data) == 26
        cast("Mock", server.on_error).assert_called()

    async def test_jsonrpc_batch_unserializable_result(
        self, jsonrpc_batch_rf: JsonRpcBatchRF, server: RpcServer, asynchronous: bool
    ) -> None:
        """An item whose result can't be serialized gets an Internal Error, other items of the batch are not affected"""
        prefix = "async_" if asynchronous else ""
        request = jsonrpc_batch_rf(
            requests=[
                (f"{prefix}simple_procedure", ("xxx", 20), False),
                (f"{prefix}unserializable_result_procedure", (), False),
                (f"{prefix}simple_procedure", ("yyy", 30), False),
                (f"{prefix}unserializable_result_procedure", (), True),
            ]
        )
        request_ids = [item.get("id") for item in json.loads(request.body)]

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.OK
        results = {item["id"]: item for item in json.loads(response.content)}
        assert len(results) == 3
        assert results[request_ids[0]]["result"] == "foo='xxx' bar=20"
        assert results[request_ids[1]]["error"] == {"code": RPC_INTERNAL_ERROR, "message": "Internal error"}
        assert "result" not in results[request_ids[1]]
        assert results[request_ids[2]]["result"] == "foo='yyy' bar=30"
        # The notification is not part of the response, its result is never serialized
        cast("Mock", server.on_error).assert_called_once()

    async def test_jsonrpc_batch_all_notif(
        self, jsonrpc_batch_rf: JsonRpcBatchRF, server: RpcServer, asynchronous: bool
    ):
        method_name = "async_simple_procedure" if asynchronous else "simple_procedure"
        request = jsonrpc_batch_rf(
            requests=[(method_name, (chr(i), random.randint(-8, 12)), True) for i in range(97, 123)]
        )

        response = await server.async_view(request)

        assert response.status_code == HTTPStatus.NO_CONTENT
        assert response.content == b""
        cast("Mock", server.on_error).assert_called()


@pytest.mark.usefixtures("all_json_deserializers", "all_json_serializers")
class TestJsonRpcAsyncBatchCancellation:
    @pytest.mark.parametrize("is_notif", [False, True], ids=["request", "notification"])
    async def test_jsonrpc_batch_cancelled_procedure(
        self, jsonrpc_batch_rf: JsonRpcBatchRF, server: RpcServer, is_notif: bool
    ):
        """Ensure a task cancellation raised by one procedure of a batch is propagated, not converted to an RPC error"""
        request = jsonrpc_batch_rf(
            requests=[
                ("simple_procedure", ("xxx", 20), False),
                ("async_cancelled_procedure", (), is_notif),
                ("async_simple_procedure", ("yyy", 20), False),
            ]
        )

        with pytest.raises(asyncio.CancelledError):
            await server.async_view(request)

        cast("Mock", server.on_error).assert_not_called()
