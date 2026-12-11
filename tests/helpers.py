import json
import xmlrpc.client
from collections.abc import Callable
from doctest import Example
from json import JSONDecodeError
from typing import Any, TypeAlias
from xml.etree import ElementTree as ET

import jsonrpcclient.sentinels
import pytest
from _pytest.main import Failed
from django.http import HttpRequest, HttpResponse
from lxml.doctestcompare import PARSE_XML, LXMLOutputChecker

from modernrpc import Protocol
from modernrpc.jsonrpc.backends.json import PythonJsonDeserializer, PythonJsonSerializer
from modernrpc.jsonrpc.backends.msgspec import MsgspecDeserializer, MsgspecSerializer
from modernrpc.jsonrpc.backends.orjson import OrjsonDeserializer, OrjsonSerializer
from modernrpc.jsonrpc.backends.rapidjson import RapidjsonDeserializer, RapidjsonSerializer
from modernrpc.jsonrpc.backends.simplejson import SimplejsonDeserializer, SimplejsonSerializer
from modernrpc.jsonrpc.backends.ujson import UjsonDeserializer, UjsonSerializer
from modernrpc.jsonrpc.handler import RequestIdType
from modernrpc.types import DictStrAny
from modernrpc.xmlrpc.backends.etree import EtreeDeserializer, EtreeSerializer
from modernrpc.xmlrpc.backends.lxml import LxmlDeserializer, LxmlSerializer
from modernrpc.xmlrpc.backends.xmlrpc import PythonXmlRpcDeserializer, PythonXmlRpcSerializer
from modernrpc.xmlrpc.backends.xmltodict import XmlToDictDeserializer, XmlToDictSerializer

XmlRpcRF: TypeAlias = Callable[..., HttpRequest]
JsonRpcRF: TypeAlias = Callable[..., HttpRequest]
JsonRpcBatchRF: TypeAlias = Callable[..., HttpRequest]

ALL_PROTOCOLS = [Protocol.XML_RPC, Protocol.JSON_RPC]
# List all backends supported in tests for deserialization (data to request object) and
# serialization (result to response data). These constants will be used to define some parametrized fixtures
# to ensure every test is run with all backend combinations
XML_DESERIALIZERS_CLASSES = [PythonXmlRpcDeserializer, XmlToDictDeserializer, EtreeDeserializer, LxmlDeserializer]
XML_SERIALIZERS_CLASSES = [PythonXmlRpcSerializer, XmlToDictSerializer, EtreeSerializer, LxmlSerializer]
JSON_DESERIALIZERS_CLASSES = [
    PythonJsonDeserializer,
    SimplejsonDeserializer,
    OrjsonDeserializer,
    MsgspecDeserializer,
    RapidjsonDeserializer,
    UjsonDeserializer,
]
JSON_SERIALIZERS_CLASSES = [
    PythonJsonSerializer,
    SimplejsonSerializer,
    OrjsonSerializer,
    MsgspecSerializer,
    RapidjsonSerializer,
    UjsonSerializer,
]


def build_xml_rpc_request_data(method: str = "dummy", params: tuple[Any, ...] = ()) -> str:
    return xmlrpc.client.dumps(methodname=method, params=tuple(params))


def build_json_rpc_request_data(
    method: str = "dummy", params: tuple[Any, ...] = (), is_notification: bool = False, req_id: RequestIdType = None
) -> DictStrAny:
    if is_notification:
        return jsonrpcclient.notification(method=method, params=params)
    return jsonrpcclient.request(method=method, params=params, id=req_id or jsonrpcclient.sentinels.NOID)


def assert_json_data_are_equal(got: str, want: str) -> None:
    # NOTE: At some point, jsondiff may be used for better JSON data comparison. For now,
    #  comparing json.loads() results seems to work well for our use cases
    assert json.loads(got) == json.loads(want)


def assert_xml_data_are_equal(got: str, want: str) -> None:
    checker = LXMLOutputChecker()
    bgot, bwant = got.encode(), want.encode()
    if not checker.check_output(bgot, bwant, PARSE_XML):
        pytest.fail(checker.output_difference(Example("", want), bgot, PARSE_XML))


def extract_xmlrpc_success_result(response: HttpResponse) -> Any:
    data, _ = xmlrpc.client.loads(response.content.decode(), use_datetime=True, use_builtin_types=True)
    return data[0]


def extract_xmlrpc_fault_data(response: HttpResponse) -> tuple[int, str]:
    # TODO : use xmlrpc.client.loads()?
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as e:
        raise Failed(f"Unable to parse XML payload:\n{response.content}") from e

    fault_code = root.find("./fault/value/struct/member/name[.='faultCode']/../value/int")
    fault_string = root.find("./fault/value/struct/member/name[.='faultString']/../value/string")

    if fault_code is None:
        raise Failed("No faultCode found!")
    if fault_string is None:
        raise Failed("No faultString found!")

    if fault_code.text is None:
        raise Failed("faultCode text is None")

    try:
        fault_code_value = int(fault_code.text)
    except ValueError as e:
        raise Failed(f'Unable to parse faultCode "{fault_code}" as int') from e

    if fault_string.text is None:
        raise Failed("faultString text is None")

    return fault_code_value, fault_string.text


def extract_jsonrpc_success_result(response: HttpResponse) -> Any:
    try:
        response_data = json.loads(response.content)
    except JSONDecodeError as e:
        raise Failed(f"Unable to parse JSON payload:\n{response.content.decode()}") from e

    try:
        result = response_data["result"]
    except KeyError as e:
        raise Failed(f'Unable to extract result from payload "{response_data}"') from e

    return result


def extract_jsonrpc_fault_data(response: HttpResponse) -> tuple[int, str]:
    try:
        response_data = json.loads(response.content)
    except JSONDecodeError as e:
        raise Failed(f"Unable to parse JSON payload:\n{response.content.decode()}") from e

    try:
        error_data = response_data["error"]
    except KeyError as e:
        raise Failed(f'Unable to extract error data from payload "{response_data}"') from e

    try:
        err_code = int(error_data["code"])
    except KeyError as e:
        raise Failed(f'Unable to extract error code from payload "{response_data}"') from e
    except ValueError as e:
        raise Failed(f'Unable to convert error code "{error_data["code"]}" to int') from e

    try:
        message = error_data["message"]
    except KeyError as e:
        raise Failed(f'Unable to extract error message from payload "{response_data}"') from e

    return err_code, message


# Invalid call structs for system.multicall, with the expected message of the corresponding fault
INVALID_MULTICALL_CALLS = {
    "call-str": ("simple_procedure", "system.multicall call should be a struct, str given"),
    "call-array": (["simple_procedure", ["x", 1]], "system.multicall call should be a struct, list given"),
    "call-int": (5, "system.multicall call should be a struct, int given"),
    "missing-methodName": ({"params": ["x", 1]}, 'system.multicall call should have a "methodName" member'),
    "methodName-int": (
        {"methodName": 5, "params": ["x", 1]},
        'system.multicall call "methodName" should be a string, int given',
    ),
    "methodName-array": (
        {"methodName": ["simple_procedure"], "params": ["x", 1]},
        'system.multicall call "methodName" should be a string, list given',
    ),
    "params-str": (
        {"methodName": "simple_procedure", "params": "ab"},
        'system.multicall call "params" should be an array, str given',
    ),
    "params-struct": (
        {"methodName": "simple_procedure", "params": {"foo": "x", "bar": 1}},
        'system.multicall call "params" should be an array, dict given',
    ),
    "params-int": (
        {"methodName": "simple_procedure", "params": 5},
        'system.multicall call "params" should be an array, int given',
    ),
}
