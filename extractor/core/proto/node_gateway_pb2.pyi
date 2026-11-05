import datetime

from google.protobuf import timestamp_pb2 as _timestamp_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class EnrollRequest(_message.Message):
    __slots__ = ("token", "csr_pem", "capabilities_json", "agent_version")
    TOKEN_FIELD_NUMBER: _ClassVar[int]
    CSR_PEM_FIELD_NUMBER: _ClassVar[int]
    CAPABILITIES_JSON_FIELD_NUMBER: _ClassVar[int]
    AGENT_VERSION_FIELD_NUMBER: _ClassVar[int]
    token: str
    csr_pem: str
    capabilities_json: bytes
    agent_version: str
    def __init__(self, token: _Optional[str] = ..., csr_pem: _Optional[str] = ..., capabilities_json: _Optional[bytes] = ..., agent_version: _Optional[str] = ...) -> None: ...

class EnrollResponse(_message.Message):
    __slots__ = ("node_id", "cert_pem", "ca_pem", "orchestrator_signing_keys", "heartbeat_interval_s")
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    CERT_PEM_FIELD_NUMBER: _ClassVar[int]
    CA_PEM_FIELD_NUMBER: _ClassVar[int]
    ORCHESTRATOR_SIGNING_KEYS_FIELD_NUMBER: _ClassVar[int]
    HEARTBEAT_INTERVAL_S_FIELD_NUMBER: _ClassVar[int]
    node_id: str
    cert_pem: str
    ca_pem: str
    orchestrator_signing_keys: _containers.RepeatedScalarFieldContainer[str]
    heartbeat_interval_s: int
    def __init__(self, node_id: _Optional[str] = ..., cert_pem: _Optional[str] = ..., ca_pem: _Optional[str] = ..., orchestrator_signing_keys: _Optional[_Iterable[str]] = ..., heartbeat_interval_s: _Optional[int] = ...) -> None: ...

class RenewRequest(_message.Message):
    __slots__ = ("csr_pem",)
    CSR_PEM_FIELD_NUMBER: _ClassVar[int]
    csr_pem: str
    def __init__(self, csr_pem: _Optional[str] = ...) -> None: ...

class RenewResponse(_message.Message):
    __slots__ = ("cert_pem", "not_after")
    CERT_PEM_FIELD_NUMBER: _ClassVar[int]
    NOT_AFTER_FIELD_NUMBER: _ClassVar[int]
    cert_pem: str
    not_after: _timestamp_pb2.Timestamp
    def __init__(self, cert_pem: _Optional[str] = ..., not_after: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class NodeMessage(_message.Message):
    __slots__ = ("id", "hello", "heartbeat", "ack", "result", "fail", "pong")
    ID_FIELD_NUMBER: _ClassVar[int]
    HELLO_FIELD_NUMBER: _ClassVar[int]
    HEARTBEAT_FIELD_NUMBER: _ClassVar[int]
    ACK_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    FAIL_FIELD_NUMBER: _ClassVar[int]
    PONG_FIELD_NUMBER: _ClassVar[int]
    id: str
    hello: Hello
    heartbeat: Heartbeat
    ack: Ack
    result: Result
    fail: Fail
    pong: Pong
    def __init__(self, id: _Optional[str] = ..., hello: _Optional[_Union[Hello, _Mapping]] = ..., heartbeat: _Optional[_Union[Heartbeat, _Mapping]] = ..., ack: _Optional[_Union[Ack, _Mapping]] = ..., result: _Optional[_Union[Result, _Mapping]] = ..., fail: _Optional[_Union[Fail, _Mapping]] = ..., pong: _Optional[_Union[Pong, _Mapping]] = ...) -> None: ...

class Hello(_message.Message):
    __slots__ = ("agent_version", "capabilities_json", "in_flight")
    AGENT_VERSION_FIELD_NUMBER: _ClassVar[int]
    CAPABILITIES_JSON_FIELD_NUMBER: _ClassVar[int]
    IN_FLIGHT_FIELD_NUMBER: _ClassVar[int]
    agent_version: str
    capabilities_json: bytes
    in_flight: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, agent_version: _Optional[str] = ..., capabilities_json: _Optional[bytes] = ..., in_flight: _Optional[_Iterable[str]] = ...) -> None: ...

class Heartbeat(_message.Message):
    __slots__ = ("seq", "free_slots", "in_flight", "util", "battery", "paused", "model_queue")
    SEQ_FIELD_NUMBER: _ClassVar[int]
    FREE_SLOTS_FIELD_NUMBER: _ClassVar[int]
    IN_FLIGHT_FIELD_NUMBER: _ClassVar[int]
    UTIL_FIELD_NUMBER: _ClassVar[int]
    BATTERY_FIELD_NUMBER: _ClassVar[int]
    PAUSED_FIELD_NUMBER: _ClassVar[int]
    MODEL_QUEUE_FIELD_NUMBER: _ClassVar[int]
    seq: int
    free_slots: int
    in_flight: _containers.RepeatedScalarFieldContainer[str]
    util: Utilisation
    battery: Battery
    paused: bool
    model_queue: int
    def __init__(self, seq: _Optional[int] = ..., free_slots: _Optional[int] = ..., in_flight: _Optional[_Iterable[str]] = ..., util: _Optional[_Union[Utilisation, _Mapping]] = ..., battery: _Optional[_Union[Battery, _Mapping]] = ..., paused: _Optional[bool] = ..., model_queue: _Optional[int] = ...) -> None: ...

class Utilisation(_message.Message):
    __slots__ = ("cpu", "gpu", "ram")
    CPU_FIELD_NUMBER: _ClassVar[int]
    GPU_FIELD_NUMBER: _ClassVar[int]
    RAM_FIELD_NUMBER: _ClassVar[int]
    cpu: float
    gpu: float
    ram: float
    def __init__(self, cpu: _Optional[float] = ..., gpu: _Optional[float] = ..., ram: _Optional[float] = ...) -> None: ...

class Battery(_message.Message):
    __slots__ = ("level", "charging")
    LEVEL_FIELD_NUMBER: _ClassVar[int]
    CHARGING_FIELD_NUMBER: _ClassVar[int]
    level: float
    charging: bool
    def __init__(self, level: _Optional[float] = ..., charging: _Optional[bool] = ...) -> None: ...

class Ack(_message.Message):
    __slots__ = ("attempt_id",)
    ATTEMPT_ID_FIELD_NUMBER: _ClassVar[int]
    attempt_id: str
    def __init__(self, attempt_id: _Optional[str] = ...) -> None: ...

class Result(_message.Message):
    __slots__ = ("attempt_id", "task_id", "output_json", "usage", "output_sha256", "signature")
    ATTEMPT_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    USAGE_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_SHA256_FIELD_NUMBER: _ClassVar[int]
    SIGNATURE_FIELD_NUMBER: _ClassVar[int]
    attempt_id: str
    task_id: str
    output_json: bytes
    usage: Usage
    output_sha256: bytes
    signature: bytes
    def __init__(self, attempt_id: _Optional[str] = ..., task_id: _Optional[str] = ..., output_json: _Optional[bytes] = ..., usage: _Optional[_Union[Usage, _Mapping]] = ..., output_sha256: _Optional[bytes] = ..., signature: _Optional[bytes] = ...) -> None: ...

class Usage(_message.Message):
    __slots__ = ("input_tokens", "output_tokens", "model", "duration_ms", "llm_calls")
    INPUT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    DURATION_MS_FIELD_NUMBER: _ClassVar[int]
    LLM_CALLS_FIELD_NUMBER: _ClassVar[int]
    input_tokens: int
    output_tokens: int
    model: str
    duration_ms: int
    llm_calls: int
    def __init__(self, input_tokens: _Optional[int] = ..., output_tokens: _Optional[int] = ..., model: _Optional[str] = ..., duration_ms: _Optional[int] = ..., llm_calls: _Optional[int] = ...) -> None: ...

class Fail(_message.Message):
    __slots__ = ("attempt_id", "code", "detail")
    ATTEMPT_ID_FIELD_NUMBER: _ClassVar[int]
    CODE_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    attempt_id: str
    code: str
    detail: str
    def __init__(self, attempt_id: _Optional[str] = ..., code: _Optional[str] = ..., detail: _Optional[str] = ...) -> None: ...

class Pong(_message.Message):
    __slots__ = ("nonce",)
    NONCE_FIELD_NUMBER: _ClassVar[int]
    nonce: str
    def __init__(self, nonce: _Optional[str] = ...) -> None: ...

class OrchestratorMessage(_message.Message):
    __slots__ = ("id", "welcome", "assign", "cancel", "ping", "drain", "renew")
    ID_FIELD_NUMBER: _ClassVar[int]
    WELCOME_FIELD_NUMBER: _ClassVar[int]
    ASSIGN_FIELD_NUMBER: _ClassVar[int]
    CANCEL_FIELD_NUMBER: _ClassVar[int]
    PING_FIELD_NUMBER: _ClassVar[int]
    DRAIN_FIELD_NUMBER: _ClassVar[int]
    RENEW_FIELD_NUMBER: _ClassVar[int]
    id: str
    welcome: Welcome
    assign: Assign
    cancel: Cancel
    ping: Ping
    drain: Drain
    renew: RenewNeeded
    def __init__(self, id: _Optional[str] = ..., welcome: _Optional[_Union[Welcome, _Mapping]] = ..., assign: _Optional[_Union[Assign, _Mapping]] = ..., cancel: _Optional[_Union[Cancel, _Mapping]] = ..., ping: _Optional[_Union[Ping, _Mapping]] = ..., drain: _Optional[_Union[Drain, _Mapping]] = ..., renew: _Optional[_Union[RenewNeeded, _Mapping]] = ...) -> None: ...

class Welcome(_message.Message):
    __slots__ = ("node_id", "heartbeat_interval_s", "cert_renew_after", "cancel")
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    HEARTBEAT_INTERVAL_S_FIELD_NUMBER: _ClassVar[int]
    CERT_RENEW_AFTER_FIELD_NUMBER: _ClassVar[int]
    CANCEL_FIELD_NUMBER: _ClassVar[int]
    node_id: str
    heartbeat_interval_s: int
    cert_renew_after: _timestamp_pb2.Timestamp
    cancel: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, node_id: _Optional[str] = ..., heartbeat_interval_s: _Optional[int] = ..., cert_renew_after: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., cancel: _Optional[_Iterable[str]] = ...) -> None: ...

class Assign(_message.Message):
    __slots__ = ("attempt_id", "task_id", "type", "pipeline_version", "input_json", "exec_deadline", "signature", "traceparent")
    ATTEMPT_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    PIPELINE_VERSION_FIELD_NUMBER: _ClassVar[int]
    INPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    EXEC_DEADLINE_FIELD_NUMBER: _ClassVar[int]
    SIGNATURE_FIELD_NUMBER: _ClassVar[int]
    TRACEPARENT_FIELD_NUMBER: _ClassVar[int]
    attempt_id: str
    task_id: str
    type: str
    pipeline_version: str
    input_json: bytes
    exec_deadline: _timestamp_pb2.Timestamp
    signature: bytes
    traceparent: str
    def __init__(self, attempt_id: _Optional[str] = ..., task_id: _Optional[str] = ..., type: _Optional[str] = ..., pipeline_version: _Optional[str] = ..., input_json: _Optional[bytes] = ..., exec_deadline: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., signature: _Optional[bytes] = ..., traceparent: _Optional[str] = ...) -> None: ...

class Cancel(_message.Message):
    __slots__ = ("attempt_id", "reason")
    ATTEMPT_ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    attempt_id: str
    reason: str
    def __init__(self, attempt_id: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class Ping(_message.Message):
    __slots__ = ("nonce",)
    NONCE_FIELD_NUMBER: _ClassVar[int]
    nonce: str
    def __init__(self, nonce: _Optional[str] = ...) -> None: ...

class Drain(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class RenewNeeded(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class FetchSourceRequest(_message.Message):
    __slots__ = ("attempt_id", "offset")
    ATTEMPT_ID_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    attempt_id: str
    offset: int
    def __init__(self, attempt_id: _Optional[str] = ..., offset: _Optional[int] = ...) -> None: ...

class SourceChunk(_message.Message):
    __slots__ = ("data", "total_size", "content_type", "sha256_hex")
    DATA_FIELD_NUMBER: _ClassVar[int]
    TOTAL_SIZE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_TYPE_FIELD_NUMBER: _ClassVar[int]
    SHA256_HEX_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    total_size: int
    content_type: str
    sha256_hex: str
    def __init__(self, data: _Optional[bytes] = ..., total_size: _Optional[int] = ..., content_type: _Optional[str] = ..., sha256_hex: _Optional[str] = ...) -> None: ...
