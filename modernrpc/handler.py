import logging
from abc import ABC, abstractmethod
from http import HTTPStatus
from typing import Any, ClassVar, Generic

from django.http import HttpRequest

from modernrpc.constants import Protocol
from modernrpc.core import RpcRequestContext
from modernrpc.exceptions import RPCException, RPCMethodNotFound
from modernrpc.types import RequestType, RpcErrorResult, RpcSuccessResult

logger = logging.getLogger(__name__)


class RpcHandler(ABC, Generic[RequestType]):
    """Base class for concrete RPC Handlers. Provide an interface as well as some common methods implementations."""

    protocol: Protocol
    valid_content_types: ClassVar[list[str]]
    response_content_type: str
    success_result_type: type[RpcSuccessResult[RequestType]]
    error_result_type: type[RpcErrorResult[RequestType]]

    @classmethod
    def can_handle(cls, request: HttpRequest) -> bool:
        """
        Return True if this instance can handle the given request.

        The default implementation will check Content-Type for a supported value
        """
        content_type = request.content_type or ""
        return content_type.lower() in cls.valid_content_types

    def build_success_result(self, request: RequestType, data: Any) -> RpcSuccessResult[RequestType]:
        """Build a RpcSuccessResult for the given request. Subclass may override this method to customize the output"""
        return self.success_result_type(request=request, data=data)

    def build_error_result(
        self, request: RequestType, code: int, message: str, data: Any = None
    ) -> RpcErrorResult[RequestType]:
        """Build a RpcErrorResult from the given request with given code and message. Subclasses may override this
        method to customize the output or execute additional code."""
        return self.error_result_type(request=request, code=code, message=message, data=data)

    @abstractmethod
    def serialize_error_result(self, exc: RPCException, context: RpcRequestContext) -> str | tuple[HTTPStatus, str]:
        """
        Serialize an error that occurred before the request could be parsed, according to the protocol implemented
        by the concrete handler. Since no request could be read, implementations must build a dummy request object
        to hold the error result (e.g. with a null id for JSON-RPC).

        :param exc: the exception describing the error, usually an RPCParseError
        :param context: the RPC request context
        :return: the serialized error content, ready to be passed to RpcServer.build_response()
        """

    def process_single_request(
        self, rpc_request: RequestType, context: RpcRequestContext
    ) -> RpcSuccessResult[RequestType] | RpcErrorResult[RequestType]:
        """Check and call the remote procedure, based on the given request dict."""

        try:
            wrapper = context.server.get_procedure_wrapper(rpc_request.method_name, self.protocol)

        except RPCMethodNotFound as exc:
            rpc_exc = context.server.on_error(exc, context)
            return self.build_error_result(
                request=rpc_request, code=rpc_exc.code, message=rpc_exc.message, data=rpc_exc.data
            )

        try:
            result_data = wrapper.execute(context, rpc_request.args, getattr(rpc_request, "kwargs", None))

        except Exception as exc:  # ruff: ignore[BLE001]
            rpc_exc = context.server.on_error(exc, context)
            return self.build_error_result(
                request=rpc_request, code=rpc_exc.code, message=rpc_exc.message, data=rpc_exc.data
            )

        return self.build_success_result(rpc_request, result_data)

    async def aprocess_single_request(
        self, rpc_request: RequestType, context: RpcRequestContext
    ) -> RpcSuccessResult[RequestType] | RpcErrorResult[RequestType]:
        """
        Asynchronous version of process_single_request().
        Check and call the remote procedure, based on the given request dict.
        """

        try:
            wrapper = context.server.get_procedure_wrapper(rpc_request.method_name, self.protocol)

        except RPCMethodNotFound as exc:
            rpc_exc = context.server.on_error(exc, context)
            return self.build_error_result(
                request=rpc_request, code=rpc_exc.code, message=rpc_exc.message, data=rpc_exc.data
            )

        try:
            result_data = await wrapper.aexecute(context, rpc_request.args, getattr(rpc_request, "kwargs", None))

        except Exception as exc:  # ruff: ignore[BLE001]
            rpc_exc = context.server.on_error(exc, context)
            return self.build_error_result(
                request=rpc_request, code=rpc_exc.code, message=rpc_exc.message, data=rpc_exc.data
            )

        return self.build_success_result(rpc_request, result_data)

    @abstractmethod
    def process_request(self, request_body: str, context: RpcRequestContext) -> str | tuple[HTTPStatus, str]:
        """
        Fully process a request. Return the str content ready to be sent as HttpResponse.

        This is the only method the view is supposed to call after choosing the right handler.
        Concrete implementation must perform all work here, according to its protocol specifications.

        Important: This method should delegate concrete procedure execution to process_single_request(). This will
        help to implement multi-request (JSON-RPC batch / XML-RPC system.multicall) features.

        Implementations of this method must ensure no exception is raised from here. All code must be secured
        to return a proper RPC error response on any exception.
        """

    @abstractmethod
    async def aprocess_request(self, request_body: str, context: RpcRequestContext) -> str | tuple[HTTPStatus, str]:
        """
        Asynchronous version of process_request(). It takes the same arguments and returns the same result.
        Delegates its work to aprocess_single_request() instead of process_single_request() for async support.
        """
