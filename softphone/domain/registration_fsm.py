"""FSM de registro (spec v2, §8.3). Pura; uma instância lógica por conta.

``RESP_401_407`` é a 1ª resposta de desafio (reenvia com auth); a repetida
(``RESP_401_407_REPEATED``, 2º desafio sem ``stale=true``) leva a FAILED.
O chamador (RegistrationManager) decide qual dos dois emitir.
"""

from __future__ import annotations

from enum import Enum

from softphone.domain.enums import InvalidTransition, RegState

__all__ = ["RegEvent", "InvalidTransition", "transition", "backoff_delay", "TABLE"]

BACKOFF_BASE_S = 5
BACKOFF_MAX_S = 120


class RegEvent(str, Enum):
    REGISTER = "register"
    UNREGISTER = "unregister"
    RESP_401_407 = "resp_401_407"
    RESP_401_407_REPEATED = "resp_401_407_repeated"
    RESP_200 = "resp_200"
    RESP_4XX_5XX = "resp_4xx_5xx"
    TIMEOUT = "timeout"
    REFRESH_TIMER = "refresh_timer"
    RETRY_TIMER = "retry_timer"
    NETWORK_DOWN = "network_down"


R = RegState
E = RegEvent

TABLE: dict[tuple[RegState, RegEvent], RegState] = {
    (R.UNREGISTERED, E.REGISTER): R.REGISTERING,
    (R.REGISTERING, E.RESP_401_407): R.REGISTERING,
    (R.REGISTERING, E.RESP_200): R.REGISTERED,
    (R.REGISTERING, E.RESP_401_407_REPEATED): R.FAILED,
    (R.REGISTERING, E.RESP_4XX_5XX): R.FAILED,
    (R.REGISTERING, E.TIMEOUT): R.FAILED,
    (R.REGISTERED, E.REFRESH_TIMER): R.REGISTERING,
    (R.REGISTERED, E.UNREGISTER): R.UNREGISTERING,
    (R.UNREGISTERING, E.RESP_200): R.UNREGISTERED,
    (R.UNREGISTERING, E.TIMEOUT): R.UNREGISTERED,
    (R.FAILED, E.REGISTER): R.REGISTERING,
    (R.FAILED, E.RETRY_TIMER): R.REGISTERING,
}
for _st in RegState:
    TABLE[(_st, E.NETWORK_DOWN)] = R.FAILED
del _st


def transition(state: RegState, event: RegEvent | str) -> RegState:
    state = RegState(state)
    try:
        ev = RegEvent(event)
    except ValueError:
        raise InvalidTransition(f"Evento desconhecido {event!r} em {state.value}") from None
    try:
        return TABLE[(state, ev)]
    except KeyError:
        raise InvalidTransition(f"Evento {ev.value!r} inválido em {state.value}") from None


def backoff_delay(attempt: int) -> int:
    """Atraso (s) do retry em FAILED: 5, 10, 20, 40, 80, 120, 120... (attempt a partir de 0)."""
    return min(BACKOFF_BASE_S * (2 ** min(max(0, attempt), 10)), BACKOFF_MAX_S)
