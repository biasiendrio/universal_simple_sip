"""Enums do domínio (spec v2, §3.1). Nomes imutáveis."""

from enum import Enum


class InvalidTransition(Exception):
    """Evento inválido para o estado atual de uma FSM."""


class RegState(str, Enum):
    UNREGISTERED = "UNREGISTERED"
    REGISTERING = "REGISTERING"
    REGISTERED = "REGISTERED"
    FAILED = "FAILED"
    UNREGISTERING = "UNREGISTERING"


class CallState(str, Enum):
    IDLE = "IDLE"
    DIALING = "DIALING"
    RINGING = "RINGING"
    INCOMING = "INCOMING"
    ANSWERING = "ANSWERING"
    CONNECTED = "CONNECTED"
    HELD = "HELD"  # espera LOCAL (enviamos a=sendonly); espera remota = flag remote_hold
    TERMINATING = "TERMINATING"
    CANCELLING = "CANCELLING"
    ENDED = "ENDED"


class Direction(str, Enum):
    IN = "IN"
    OUT = "OUT"


class EndReason(str, Enum):
    LOCAL_HANGUP = "LOCAL_HANGUP"
    REMOTE_HANGUP = "REMOTE_HANGUP"
    CANCELLED = "CANCELLED"
    REJECTED_LOCAL = "REJECTED_LOCAL"
    REJECTED_REMOTE = "REJECTED_REMOTE"
    BUSY = "BUSY"
    MISSED = "MISSED"
    TIMEOUT = "TIMEOUT"
    NETWORK_ERROR = "NETWORK_ERROR"
    FAILED = "FAILED"
    TRANSFERRED = "TRANSFERRED"
