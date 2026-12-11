import functools
import logging
from collections.abc import Callable, Coroutine
from http import HTTPStatus
from typing import Any

from asgiref.sync import iscoroutinefunction
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.utils.log import log_response
from django.utils.module_loading import import_string
from django.views.decorators.csrf import csrf_exempt

from modernrpc.compat import async_csrf_exempt
from modernrpc.config import settings
from modernrpc.constants import NOT_SET, SYSTEM_NAMESPACE_DOTTED_PATH, Protocol
from modernrpc.core import ProcedureWrapper, RpcRequestContext
from modernrpc.exceptions import (
    RPCException,
    RPCInternalError,
    RPCInvalidRequest,
    RPCMarshallingError,
    RPCMethodNotFound,
    RPCParseError,
)
from modernrpc.handler import RpcHandler
from modernrpc.helpers import check_flags_compatibility, ensure_sequence, first_true
from modernrpc.types import AuthPredicateType, FuncOrCoro, RpcRequest
from modernrpc.views import handle_rpc_request, handle_rpc_request_async

logger = logging.getLogger(__name__)

RpcErrorHandler = Callable[[BaseException, RpcRequestContext], None]


class RegistryMixin:
    """
    Common logic for both RpcNamespace and RpcServer classes.
    Provide methods to register RPC procedures into an internal registry.
    """

    def __init__(self, auth: AuthPredicateType = NOT_SET) -> None:
        self.check_auth_predicates(auth)
        self._registry: dict[str, ProcedureWrapper] = {}
        self.auth = auth

    def register_procedure(
        self,
        procedure: FuncOrCoro | None = None,
        name: str | None = None,
        protocol: Protocol = Protocol.ALL,
        auth: AuthPredicateType = NOT_SET,
        context_target: str | None = None,
    ) -> Callable[..., Any]:
        """
        Registers a procedure for handling RPC (Remote Procedure Call) requests. This function can be used as a
        decorator to register the given callable function as an RPC procedure.

        :param procedure: A callable function to be registered as an RPC procedure
        :param name: A custom name for the procedure. If not provided, the callable function's name is used by default.
        :param protocol: Specifies the protocol (e.g., JSON-RPC, XML-RPC) under which the procedure can be executed.
                         Defaults: Protocol.ALL
        :param auth: Defines user authentication settings or access rules for the procedure. Defaults to NOT_SET, in
                     which case the server's authentication settings will be used.
        :param context_target: Specify the procedure argument name for accessing the RPC request context.

        :raises ValueError: If a procedure can't be registered, or if an asynchronous auth predicate is given
        """

        def decorated(func: FuncOrCoro) -> FuncOrCoro:
            if name and name.startswith("rpc."):
                raise ValueError(
                    'According to JSON-RPC specs, method names starting with "rpc." are reserved for system extensions '
                    "and must not be used. See https://www.jsonrpc.org/specification#extensions for more information."
                )

            auth_predicate = self.auth if auth is NOT_SET else auth
            self.check_auth_predicates(auth_predicate)

            wrapper = ProcedureWrapper(
                func, name, protocol=protocol, auth=auth_predicate, context_target=context_target
            )

            if wrapper.name in self._registry and wrapper != self._registry[wrapper.name]:
                raise ValueError(f"Procedure {wrapper.name} is already registered")

            self._registry[wrapper.name] = wrapper
            logger.debug(f"Registered procedure {wrapper.name} into {self.__class__.__name__} instance")
            return func

        # If @server.register_procedure() is used with parenthesis (with or without argument)
        if procedure is None:
            return decorated

        # If @server.register_procedure is used without a parenthesis
        return decorated(procedure)

    @property
    def procedures(self) -> dict[str, ProcedureWrapper]:
        return self._registry

    @staticmethod
    def check_auth_predicates(auth: AuthPredicateType) -> None:
        """
        Ensure the given authentication predicate(s) can be used to protect procedures.

        :raises ValueError: If any predicate is an asynchronous callable (not supported yet)
        """
        if auth is NOT_SET or not auth:
            return

        for predicate in ensure_sequence(auth):
            # ruff: ignore[B004]
            if iscoroutinefunction(predicate) or iscoroutinefunction(getattr(predicate, "__call__", None)):
                raise ValueError(
                    f"Asynchronous authentication predicates are not supported yet ({predicate!r}). "
                    "Please use a synchronous callable instead."
                )


class RpcNamespace(RegistryMixin):
    """Registry for RPC procedures belonging to a given namespace."""


class RpcServer(RegistryMixin):
    """Base class to store all remote procedures for a given entry point"""

    def __init__(
        self,
        register_system_procedures: bool = True,
        supported_protocol: Protocol = Protocol.ALL,
        auth: AuthPredicateType = NOT_SET,
        error_handler: RpcErrorHandler | None = None,
        redirect_get_request_to: str | Callable[..., Any] | None = None,
        default_encoding: str = settings.MODERNRPC_DEFAULT_ENCODING,
        expose_internal_errors: bool | None = None,
        max_batch_size: int | NOT_SET | None = NOT_SET,
    ) -> None:
        super().__init__(auth)
        handler_classes = filter(
            lambda cls: check_flags_compatibility(cls.protocol, supported_protocol),
            (import_string(klass) for klass in settings.MODERNRPC_HANDLERS),
        )
        self.handlers: list[RpcHandler[RpcRequest]] = [klass() for klass in handler_classes]

        if register_system_procedures:
            system_namespace = import_string(SYSTEM_NAMESPACE_DOTTED_PATH)
            self.register_namespace(system_namespace, "system")

        self.error_handler = error_handler
        self.redirect_get_request_target = redirect_get_request_to
        self.default_encoding = default_encoding
        self.expose_internal_errors: bool = (
            settings.MODERNRPC_EXPOSE_INTERNAL_ERRORS if expose_internal_errors is None else expose_internal_errors
        )
        self.max_batch_size: int | None = (
            settings.MODERNRPC_MAX_BATCH_SIZE if max_batch_size is NOT_SET else max_batch_size
        )

    def register_namespace(self, namespace: RpcNamespace, name: str | None = None) -> None:
        """Register all procedures from given namespace into the top-level server."""
        if name:
            prefix = name + "."
            logger.debug(
                f"About to register {len(namespace.procedures)} procedure(s) "
                f"from namespace '{name}' into the top-level server"
            )
        else:
            prefix = ""
            logger.debug(
                f"About to register {len(namespace.procedures)} procedure(s) "
                f"from unnamed namespace into the top-level server"
            )

        for procedure_name, wrapper in namespace.procedures.items():
            self.register_procedure(
                wrapper.func_or_coro,
                name=f"{prefix}{procedure_name}",
                protocol=wrapper.protocol,
                auth=wrapper.auth,
                context_target=wrapper.context_target,
            )

    def get_procedure_wrapper(self, name: str, protocol: Protocol) -> ProcedureWrapper:
        """Return the procedure wrapper with given name compatible with given protocol, or raise RPCMethodNotFound"""
        try:
            wrapper = self.procedures[name]
        except KeyError:
            raise RPCMethodNotFound(name) from None
        except TypeError:
            # An unhashable "name" (list, dict, ...) submitted by the client cannot be a registered procedure
            raise RPCMethodNotFound(name) from None

        if check_flags_compatibility(wrapper.protocol, protocol):
            return wrapper

        raise RPCMethodNotFound(name) from None

    def get_request_handler(self, request: HttpRequest) -> RpcHandler[RpcRequest] | None:
        """Return the first handler that can handle the given request, or None if no handler can handle it."""
        return first_true(self.handlers, pred=lambda handler: handler.can_handle(request), default=None)

    def check_batch_size(self, size: int) -> None:
        """
        Raise RPCInvalidRequest if the given number of calls exceeds the maximum allowed in a single request
        (JSON-RPC batch request or XML-RPC system.multicall).
        """
        if self.max_batch_size is not None and size > self.max_batch_size:
            raise RPCInvalidRequest(f"too many calls in a single request ({size}), maximum is {self.max_batch_size}")

    def on_error(self, exception: BaseException, context: RpcRequestContext) -> RPCException:
        """
        Convert the given exception into an RPCException used to build the error response.

        If an error handler is defined, it is called first. If it raises an exception, this one replaces the original.
        Then, RPCException subclasses are returned as is. Any other exception (and serialization errors) are logged and
        converted into an RPCInternalError. Unless ``expose_internal_errors`` is enabled, the returned error has a
        generic message to avoid leaking implementation details to the client.
        """
        if self.error_handler:
            try:
                self.error_handler(exception, context)
            except Exception as exc:  # ruff: ignore[BLE001]
                exception = exc

        if isinstance(exception, RPCException) and not isinstance(exception, RPCMarshallingError):
            return exception

        logger.error("Unexpected error while processing RPC request: %s", exception, exc_info=exception)

        if not self.expose_internal_errors:
            return RPCInternalError()
        if isinstance(exception, RPCException):
            return exception
        return RPCInternalError(message=str(exception))

    def build_method_not_allowed_response(self, request: HttpRequest) -> HttpResponseNotAllowed:
        """
        Build an HttpResponseNotAllowed instance with the correct list of allowed methods.
        """
        allowed_methods = ["GET", "POST"] if self.redirect_get_request_target else ["POST"]
        response = HttpResponseNotAllowed(allowed_methods)
        log_response(f"Method Not Allowed ({request.method}): {request.path}", response=response, request=request)
        return response

    def check_request(self, request: HttpRequest) -> HttpResponse | None:
        """
        Check incoming request for common issues. When everything is fine, return None. Else, return the appropriate
        HttpResponse instance.

        :param request: Request instance as received by Django
        :return: A response instance (HttpResponsePermanentRedirect, HttpResponseNotAllowed, HttpResponse) or None
        """
        if request.method == "GET":
            if self.redirect_get_request_target:
                return redirect(to=self.redirect_get_request_target, permanent=True)

            return self.build_method_not_allowed_response(request)

        if request.method != "POST":
            return self.build_method_not_allowed_response(request)

        if not request.content_type:
            return HttpResponse(
                "Unable to handle your request, the Content-Type header is mandatory to allow server "
                "to determine which handler can interpret your request.",
                status=HTTPStatus.BAD_REQUEST,
                content_type="text/plain",
            )
        return None

    def decode_request_body(self, request: HttpRequest) -> str:
        """
        Decode the request body, using the charset declared in the Content-Type header or the server default
        encoding.

        :raise RPCParseError: if the body can't be decoded with the selected encoding
        """
        encoding = request.encoding or self.default_encoding
        try:
            return request.body.decode(encoding)

        # Note: UnicodeError is the parent of UnicodeDecodeError and may be raised by some codecs.
        #  Other exceptions, like TypeError (invalid argument given to bytes.decode() or LookupError (invalid codec)
        #  must be handled globally and converted to a 500 error.
        except UnicodeError:
            message = f'Request body cannot be parsed as "{encoding}" data. '
            if request.encoding:
                message += (
                    "Please make sure you set the correct value in the charset directive of "
                    'the request\'s "Content-Type" header.'
                )
            else:
                message += (
                    f'When no charset is set with the request\'s "Content-Type" header, '
                    f"the default server value is used: {self.default_encoding}."
                )
            raise RPCParseError(message) from None

    @staticmethod
    def build_response(handler: RpcHandler[RpcRequest], result_data: str | tuple[int, str]) -> HttpResponse:
        """Build an HttpResponse instance from the given handler and result data."""
        if isinstance(result_data, tuple) and len(result_data) == 2:
            status, result_data = result_data
        else:
            status = HTTPStatus.OK

        return HttpResponse(result_data, status=status, content_type=handler.response_content_type)

    @property
    def view(self) -> Callable[[HttpRequest], HttpResponse]:
        """
        Returns a synchronous view function that can be used in Django URL patterns.
        The view is decorated with csrf_exempt and require_POST.

        :return: A callable view function
        """
        view_func = functools.partial(handle_rpc_request, server=self)
        return csrf_exempt(view_func)

    @property
    def async_view(self) -> Callable[[HttpRequest], Coroutine[None, None, HttpResponse]]:
        """
        Returns an asynchronous view function that can be used in Django URL patterns.
        The view is decorated with csrf_exempt and require_POST.

        :return: An awaitable async view function
        """
        view_func = functools.partial(handle_rpc_request_async, server=self)
        return async_csrf_exempt(view_func)
