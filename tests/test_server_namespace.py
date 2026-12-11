from typing import Any
from unittest.mock import Mock

import pytest
from django.test import RequestFactory
from helpers import ALL_PROTOCOLS
from pytest_django import Settings

from modernrpc import Protocol, RpcNamespace, RpcServer
from modernrpc.exceptions import AuthenticationError, RPCMethodNotFound
from modernrpc.handler import RpcHandler
from modernrpc.jsonrpc.handler import JsonRpcHandler
from modernrpc.types import RpcRequest
from modernrpc.xmlrpc.handler import XmlRpcHandler


class TestJsonRpcHandler:
    handler = JsonRpcHandler()

    def test_response_content_type(self) -> None:
        assert self.handler.response_content_type == "application/json"


class TestXmlRpcHandler:
    handler = XmlRpcHandler()

    def test_response_content_type(self) -> None:
        assert self.handler.response_content_type == "application/xml"


class TestInitialRpcServer:
    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_procedure_unregistered(self, proto: Protocol) -> None:
        server = RpcServer()
        with pytest.raises(RPCMethodNotFound):
            server.get_procedure_wrapper("foo", proto)

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    @pytest.mark.parametrize("name", [["foo"], {"foo": "bar"}, {"foo"}], ids=["list", "dict", "set"])
    def test_procedure_unhashable_name(self, proto: Protocol, name: Any) -> None:
        """An unhashable procedure name must be reported as 'method not found', not raise a TypeError"""
        server = RpcServer()
        with pytest.raises(RPCMethodNotFound):
            server.get_procedure_wrapper(name, proto)

    def test_supported_handlers(self) -> None:
        """Check that a fresh RPCServer 'supported_handlers' is correct with its initialization"""

        handlers = RpcServer().handlers

        assert len(handlers) == 2
        assert isinstance(handlers[0], JsonRpcHandler)
        assert isinstance(handlers[1], XmlRpcHandler)

    @pytest.mark.parametrize(
        ("proto", "handler_klass"),
        [
            (Protocol.JSON_RPC, JsonRpcHandler),
            (Protocol.XML_RPC, XmlRpcHandler),
        ],
    )
    def test_specific_protocol_handlers(self, proto: Protocol, handler_klass: type[RpcHandler[RpcRequest]]) -> None:
        assert len(RpcServer(supported_protocol=proto).handlers) == 1
        assert isinstance(RpcServer(supported_protocol=proto).handlers[0], handler_klass)

    def test_get_jsonrpc_handler(self, rf: RequestFactory, jsonrpc_content_type: str) -> None:
        """Check that the correct handler is retrieved from the request's Content-Type header"""

        # Build a dummy request. The only important thing is its "Content-Type"
        request = rf.post(path="dummy", content_type=jsonrpc_content_type)

        # Server supports all protocols: OK
        assert isinstance(RpcServer().get_request_handler(request), JsonRpcHandler)

        # Server supports only JSON-RPC: OK
        handler = RpcServer(supported_protocol=Protocol.JSON_RPC).get_request_handler(request)
        assert isinstance(handler, JsonRpcHandler)

        # Server supports only XML-RPC: NOK
        handler = RpcServer(supported_protocol=Protocol.XML_RPC).get_request_handler(request)
        assert handler is None

    def test_get_xmlrpc_handler(self, rf: RequestFactory, xmlrpc_content_type: str) -> None:
        """Check that correct handler is retrieved from request's Content-Type header"""

        # Build a dummy request. The only important thing is its "Content-Type"
        request = rf.post(path="dummy", content_type=xmlrpc_content_type)

        # Server supports all protocols: OK
        assert isinstance(RpcServer().get_request_handler(request), XmlRpcHandler)

        # Server supports only XML-RPC: OK
        handler = RpcServer(supported_protocol=Protocol.XML_RPC).get_request_handler(request)
        assert isinstance(handler, XmlRpcHandler)

        # Server supports only JSON-RPC: NOK
        handler = RpcServer(supported_protocol=Protocol.JSON_RPC).get_request_handler(request)
        assert handler is None

    def test_system_procedures_disabled(self, settings: Settings) -> None:
        server = RpcServer(register_system_procedures=False)

        # Verify that system procedures are not registered
        assert "system.listMethods" not in server.procedures
        assert "system.methodSignature" not in server.procedures
        assert "system.methodHelp" not in server.procedures
        assert "system.multicall" not in server.procedures

    def test_system_procedures(self) -> None:
        server = RpcServer()

        assert "system.listMethods" in server.procedures
        assert "system.methodSignature" in server.procedures
        assert "system.methodHelp" in server.procedures
        assert "system.multicall" in server.procedures


def dummy_procedure() -> bool:
    return True


class TestRpcServerRegistration:
    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_procedure_registration(self, proto: Protocol) -> None:
        dummy_server = RpcServer()

        dummy_server.register_procedure(dummy_procedure)
        wrapper = dummy_server.get_procedure_wrapper("dummy_procedure", proto)

        assert wrapper.func_or_coro == dummy_procedure
        assert wrapper.name == "dummy_procedure"

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_procedure_registration_custom_name(self, proto: Protocol) -> None:
        dummy_server = RpcServer()

        dummy_server.register_procedure(dummy_procedure, name="foo")

        wrapper = dummy_server.get_procedure_wrapper("foo", proto)
        assert wrapper.func_or_coro == dummy_procedure
        assert wrapper.name == "foo"

        with pytest.raises(RPCMethodNotFound):
            dummy_server.get_procedure_wrapper("dummy_procedure", proto)

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_procedure_registration_with_invalid_name(self, proto: Protocol) -> None:
        dummy_server = RpcServer()

        with pytest.raises(ValueError, match=r'method names starting with "rpc." are reserved for system extensions'):
            dummy_server.register_procedure(dummy_procedure, name="rpc.foo")

        with pytest.raises(RPCMethodNotFound):
            dummy_server.get_procedure_wrapper("rpc.foo", proto)

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_server_registration_auth(self, proto: Protocol) -> None:
        server_auth_callbacks = [Mock(), Mock()]
        server = RpcServer(auth=server_auth_callbacks)

        server.register_procedure(dummy_procedure)

        wrapper = server.get_procedure_wrapper("dummy_procedure", proto)
        assert wrapper.auth == server_auth_callbacks

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_server_registration_auth_overrides(self, rf: RequestFactory, proto: Protocol) -> None:
        server_auth_callback = Mock(return_value=False)
        server = RpcServer(auth=server_auth_callback)

        server.register_procedure(dummy_procedure, auth=None)

        wrapper = server.get_procedure_wrapper("dummy_procedure", proto)
        assert wrapper.auth is None
        assert wrapper.check_permissions(rf.post("/")) is True
        server_auth_callback.assert_not_called()

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_namespace_registration_server_auth(self, rf: RequestFactory, proto: Protocol) -> None:
        server_auth_callback = Mock(return_value=True)
        server = RpcServer(auth=server_auth_callback)

        namespace = RpcNamespace()

        namespace.register_procedure(dummy_procedure)
        server.register_namespace(namespace)

        wrapper = server.get_procedure_wrapper("dummy_procedure", proto)

        assert wrapper.auth is server_auth_callback
        assert wrapper.check_permissions(rf.post("/")) is True
        server_auth_callback.assert_called_once()

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_namespace_registration_auth(self, rf: RequestFactory, proto: Protocol) -> None:
        server_auth_callback = Mock(return_value=True)
        server = RpcServer(auth=server_auth_callback)

        namespace_auth_callback = Mock(return_value=False)
        namespace = RpcNamespace(auth=namespace_auth_callback)

        namespace.register_procedure(dummy_procedure)
        server.register_namespace(namespace)

        wrapper = server.get_procedure_wrapper("dummy_procedure", proto)

        assert wrapper.auth is namespace_auth_callback

        dummy_post_request = rf.post("/")
        with pytest.raises(AuthenticationError):
            wrapper.check_permissions(dummy_post_request)

        namespace_auth_callback.assert_called_once()
        server_auth_callback.assert_not_called()

    @pytest.mark.parametrize("proto", ALL_PROTOCOLS)
    def test_namespace_registration_auth_overrides(self, rf: RequestFactory, proto: Protocol) -> None:
        server_auth_callback = Mock(return_value=True)
        server = RpcServer(auth=server_auth_callback)

        namespace_auth_callback = Mock(return_value=False)
        namespace = RpcNamespace(auth=namespace_auth_callback)

        namespace.register_procedure(dummy_procedure, auth=None)
        server.register_namespace(namespace)

        wrapper = server.get_procedure_wrapper("dummy_procedure", proto)

        assert wrapper.auth is None
        assert wrapper.check_permissions(rf.post("/")) is True
        namespace_auth_callback.assert_not_called()
        server_auth_callback.assert_not_called()


class TestRpcNamespace:
    @pytest.fixture
    def namespace(self) -> RpcNamespace:
        return RpcNamespace()

    def test_unregistered(self, namespace: RpcNamespace) -> None:
        server = RpcServer()

        assert "dummy_procedure" not in server.procedures
        assert "dummy_procedure" not in namespace.procedures

    def test_valid_namespace_registration(self, namespace: RpcNamespace) -> None:
        namespace.register_procedure(dummy_procedure, name="bar")

        assert "dummy_procedure" not in namespace.procedures
        assert "bar" in namespace.procedures

        server = RpcServer()
        server.register_namespace(namespace, "foo")

        assert "dummy_procedure" not in server.procedures
        assert "foo.bar" in server.procedures

    def test_forbidden_namespace_registration(self, namespace: RpcNamespace) -> None:
        namespace.register_procedure(dummy_procedure, name="bar")
        server = RpcServer()

        with pytest.raises(ValueError, match=r'method names starting with "rpc." are reserved for system extensions'):
            server.register_namespace(namespace, "rpc")

        assert "dummy_procedure" not in server.procedures
        assert "bar" not in server.procedures
        assert "rpc.bar" not in server.procedures
        assert "rpc.dummy_procedure" not in server.procedures


async def async_predicate(_: Any) -> bool:
    return True


class AsyncCallablePredicate:
    async def __call__(self, _: Any) -> bool:
        return True


def sync_predicate(_: Any) -> bool:
    return True


ASYNC_AUTH_VALUES = [
    async_predicate,
    AsyncCallablePredicate(),
    [sync_predicate, async_predicate],
    (async_predicate,),
]


class TestAsyncAuthPredicates:
    """Asynchronous authentication predicates are not supported (yet): they must be rejected at registration time"""

    @pytest.mark.parametrize("auth", ASYNC_AUTH_VALUES)
    def test_server_with_async_auth(self, auth: Any) -> None:
        with pytest.raises(ValueError, match=r"Asynchronous authentication predicates are not supported"):
            RpcServer(auth=auth)

    @pytest.mark.parametrize("auth", ASYNC_AUTH_VALUES)
    def test_namespace_with_async_auth(self, auth: Any) -> None:
        with pytest.raises(ValueError, match=r"Asynchronous authentication predicates are not supported"):
            RpcNamespace(auth=auth)

    @pytest.mark.parametrize("auth", ASYNC_AUTH_VALUES)
    def test_procedure_with_async_auth(self, auth: Any) -> None:
        server = RpcServer()

        with pytest.raises(ValueError, match=r"Asynchronous authentication predicates are not supported"):
            server.register_procedure(dummy_procedure, auth=auth)

        assert "dummy_procedure" not in server.procedures

    @pytest.mark.parametrize("auth", [sync_predicate, [sync_predicate, Mock()], None])
    def test_sync_auth_accepted(self, auth: Any) -> None:
        server = RpcServer(auth=auth)
        server.register_procedure(dummy_procedure, auth=auth)

        assert server.procedures["dummy_procedure"].auth == auth
