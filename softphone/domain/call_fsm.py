"""FSM de chamada (spec v2, §8.2). Pura: ``transition(state, event) -> state``.

Evento inválido para o estado levanta ``InvalidTransition``. ``ENDED`` é terminal:
qualquer evento é ignorado (permanece ``ENDED``).
"""

from __future__ import annotations

from enum import Enum

from softphone.domain.enums import CallState, InvalidTransition

__all__ = ["CallEvent", "InvalidTransition", "transition", "TABLE"]


class CallEvent(str, Enum):
    DIAL = "dial"
    INVITE_RECEIVED = "invite_received"
    RESP_180_183 = "resp_180_183"
    RESP_2XX = "resp_2xx"
    RESP_3XX_6XX = "resp_3xx_6xx"
    RESP_487 = "resp_487"
    RESP_2XX_BYE = "resp_2xx_bye"
    TIMEOUT = "timeout"
    TIMEOUT_ACK = "timeout_ack"
    HANGUP = "hangup"
    ANSWER = "answer"
    REJECT = "reject"
    CANCEL_RECEIVED = "cancel_received"
    ACK_RECEIVED = "ack_received"
    BYE_RECEIVED = "bye_received"
    HOLD = "hold"
    UNHOLD = "unhold"


S = CallState
E = CallEvent

TABLE: dict[tuple[CallState, CallEvent], CallState] = {
    (S.IDLE, E.DIAL): S.DIALING,
    (S.IDLE, E.INVITE_RECEIVED): S.INCOMING,
    (S.DIALING, E.RESP_180_183): S.RINGING,
    (S.INCOMING, E.ANSWER): S.ANSWERING,
    (S.INCOMING, E.REJECT): S.ENDED,
    (S.INCOMING, E.HANGUP): S.ENDED,
    (S.INCOMING, E.CANCEL_RECEIVED): S.ENDED,  # MISSED
    (S.ANSWERING, E.ACK_RECEIVED): S.CONNECTED,
    (S.ANSWERING, E.HANGUP): S.TERMINATING,  # BYE (novo na v2)
    (S.ANSWERING, E.TIMEOUT_ACK): S.ENDED,
    (S.ANSWERING, E.BYE_RECEIVED): S.ENDED,
    (S.CONNECTED, E.HOLD): S.HELD,
    (S.HELD, E.UNHOLD): S.CONNECTED,
    (S.CONNECTED, E.UNHOLD): S.CONNECTED,  # idempotente
    (S.HELD, E.HOLD): S.HELD,  # idempotente
    (S.CONNECTED, E.HANGUP): S.TERMINATING,
    (S.HELD, E.HANGUP): S.TERMINATING,
    (S.CONNECTED, E.BYE_RECEIVED): S.ENDED,
    (S.HELD, E.BYE_RECEIVED): S.ENDED,
    (S.CANCELLING, E.RESP_487): S.ENDED,
    (S.CANCELLING, E.TIMEOUT): S.ENDED,
    (S.CANCELLING, E.RESP_2XX): S.TERMINATING,  # corrida: ACK + BYE
    (S.TERMINATING, E.RESP_2XX_BYE): S.ENDED,
    (S.TERMINATING, E.TIMEOUT): S.ENDED,
}
for _st in (S.DIALING, S.RINGING):
    TABLE[(_st, E.RESP_2XX)] = S.CONNECTED
    TABLE[(_st, E.RESP_3XX_6XX)] = S.ENDED
    TABLE[(_st, E.TIMEOUT)] = S.ENDED
    TABLE[(_st, E.HANGUP)] = S.CANCELLING
del _st


def transition(state: CallState, event: CallEvent | str) -> CallState:
    state = CallState(state)
    if state is S.ENDED:
        return S.ENDED
    try:
        ev = CallEvent(event)
    except ValueError:
        raise InvalidTransition(f"Evento desconhecido {event!r} em {state.value}") from None
    try:
        return TABLE[(state, ev)]
    except KeyError:
        raise InvalidTransition(f"Evento {ev.value!r} inválido em {state.value}") from None
