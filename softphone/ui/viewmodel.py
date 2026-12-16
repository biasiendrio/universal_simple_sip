"""Modelos de visão puros (sem Tk): linhas de chamadas, botões e estado das contas."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from softphone.config.models import Account
from softphone.core.api import AccountStatus
from softphone.core.events import (
    CallStateChanged,
    IncomingCall,
    RegistrationChanged,
)
from softphone.domain.enums import CallState, Direction, RegState
from softphone.ui import formatting

# Ações possíveis dos botões de uma linha (valores usados pela UI).
ANSWER = "answer"
ANSWER_HOLD = "answer_hold"
ANSWER_END = "answer_end"
REJECT = "reject"
MUTE = "mute"
HOLD = "hold"
RESUME = "resume"
HANGUP = "hangup"

# Estados em que a chamada ativa ainda não está conectada (não dá para segurá-la).
_PENDING_STATES = (CallState.DIALING, CallState.RINGING, CallState.ANSWERING)


@dataclass(frozen=True)
class ButtonSpec:
    action: str
    label: str
    enabled: bool = True
    emphasized: bool = False  # destaque visual (ex.: "Retomar" quando nada está ativo)
    hint: str = ""  # dica (tooltip/texto) quando desabilitado ou especial


@dataclass
class CallItem:
    """Estado de uma chamada na UI (derivado dos eventos; nunca deduz ``is_active``)."""

    call_id: str
    account_id: str = ""
    account_label: str = ""
    state: CallState = CallState.IDLE
    direction: Direction = Direction.OUT
    remote_number: str = ""
    remote_name: str = ""
    connected_at: float | None = None
    muted: bool = False
    on_hold: bool = False
    remote_hold: bool = False
    is_active: bool = False
    early_media: bool = False
    reason: str = ""
    waiting: bool = False  # INCOMING com outra chamada ativa (call waiting)
    attention: bool = False  # HELD sem nenhuma ativa: destacar "Retomar"
    resume_blocked: bool = False  # ativa ainda não conectada: retomar é ignorado (R7)
    seq: int = 0

    @property
    def title(self) -> str:
        return formatting.display_name(self.remote_name, self.remote_number)

    @property
    def state_text(self) -> str:
        return formatting.call_state_text(
            self.state,
            waiting=self.waiting,
            early_media=self.early_media,
            remote_hold=self.remote_hold,
            reason=self.reason,
        )


def button_states(item: CallItem) -> list[ButtonSpec]:
    """Botões visíveis (na ordem de exibição) e se estão habilitados, por estado da linha."""
    state = item.state
    if state == CallState.INCOMING:
        if item.waiting:
            return [
                ButtonSpec(ANSWER_HOLD, "Atender (segura a atual)", emphasized=True),
                ButtonSpec(ANSWER_END, "Atender e encerrar a atual"),
                ButtonSpec(REJECT, "Rejeitar"),
            ]
        return [
            ButtonSpec(ANSWER, "Atender", emphasized=True),
            ButtonSpec(REJECT, "Rejeitar"),
        ]
    if state == CallState.CONNECTED:
        active = item.is_active
        return [
            ButtonSpec(MUTE, "Ativar som" if item.muted else "Mudo", enabled=active),
            ButtonSpec(HOLD, "Espera", enabled=active),
            ButtonSpec(HANGUP, "Desligar"),
        ]
    if state == CallState.HELD:
        hint = "Termine ou cancele a chamada atual" if item.resume_blocked else ""
        return [
            ButtonSpec(
                RESUME,
                "Retomar",
                enabled=not item.resume_blocked,
                emphasized=item.attention,
                hint=hint,
            ),
            ButtonSpec(HANGUP, "Desligar"),
        ]
    if state in (CallState.DIALING, CallState.RINGING, CallState.ANSWERING):
        return [ButtonSpec(HANGUP, "Desligar")]
    if state in (CallState.TERMINATING, CallState.CANCELLING):
        return [ButtonSpec(HANGUP, "Desligar", enabled=False)]
    return []


class CallsViewModel:
    """Mantém as linhas de chamadas (ordenadas, ativa primeiro) a partir dos eventos."""

    def __init__(self) -> None:
        self._items: dict[str, CallItem] = {}
        self._seq = 0

    # ---- entrada de dados ----
    def load(self, calls: Iterable[CallStateChanged]) -> None:
        """Carrega o instantâneo de ``api.list_calls()``."""
        self._items.clear()
        for ev in calls:
            self.apply(ev)

    def apply(self, event: object) -> bool:
        """Aplica um evento. Devolve ``True`` se as linhas mudaram."""
        if isinstance(event, IncomingCall):
            item = self._items.get(event.call_id)
            if item is None:
                item = self._new_item(event.call_id)
                item.state = CallState.INCOMING
                item.direction = Direction.IN
            item.account_id = event.account_id or item.account_id
            item.account_label = event.account_label or item.account_label
            item.remote_number = event.remote_number or item.remote_number
            item.remote_name = event.remote_name or item.remote_name
            item.waiting = bool(event.waiting)
            self._recompute()
            return True
        if isinstance(event, CallStateChanged):
            if event.state == CallState.ENDED:
                removed = self._items.pop(event.call_id, None) is not None
                self._recompute()
                return removed
            item = self._items.get(event.call_id)
            if item is None:
                item = self._new_item(event.call_id)
            item.account_id = event.account_id
            item.account_label = event.account_label or item.account_label
            item.state = event.state
            item.direction = event.direction
            item.remote_number = event.remote_number
            item.remote_name = event.remote_name
            item.connected_at = event.connected_at
            item.muted = event.muted
            item.on_hold = event.on_hold
            item.remote_hold = event.remote_hold
            item.is_active = event.is_active
            item.early_media = event.early_media
            item.reason = event.reason
            self._recompute()
            return True
        return False

    def _new_item(self, call_id: str) -> CallItem:
        self._seq += 1
        item = CallItem(call_id=call_id, seq=self._seq)
        self._items[call_id] = item
        return item

    def _recompute(self) -> None:
        """Campos derivados: waiting dinâmico, destaque de Retomar e bloqueio do retomar."""
        active = [i for i in self._items.values() if i.is_active]
        has_active = bool(active)
        pending_active = any(i.state in _PENDING_STATES for i in active)
        for item in self._items.values():
            if item.state == CallState.INCOMING:
                # waiting só enquanto existir ativa (se ela acabar, vira toque normal)
                item.waiting = has_active
            else:
                item.waiting = False
            item.attention = item.state == CallState.HELD and not has_active
            item.resume_blocked = item.state == CallState.HELD and pending_active

    # ---- consulta ----
    @property
    def rows(self) -> list[CallItem]:
        """Ativa primeiro; depois as que tocam (INCOMING), as em espera e as demais, por ordem de chegada."""

        def rank(item: CallItem) -> int:
            if item.is_active:
                return 0
            if item.state == CallState.INCOMING:
                return 1
            if item.state == CallState.HELD:
                return 2
            return 3

        return sorted(self._items.values(), key=lambda i: (rank(i), i.seq))

    @property
    def has_calls(self) -> bool:
        """Há alguma chamada não encerrada (o painel de chamadas só aparece então)."""
        return bool(self._items)

    @property
    def active(self) -> CallItem | None:
        for item in self._items.values():
            if item.is_active:
                return item
        return None

    @property
    def active_connected(self) -> CallItem | None:
        """Ativa em ``CONNECTED`` (a única que aceita DTMF, R9)."""
        item = self.active
        return item if item and item.state == CallState.CONNECTED else None

    @property
    def waiting_calls(self) -> list[CallItem]:
        return [i for i in self.rows if i.state == CallState.INCOMING and i.waiting]

    def get(self, call_id: str) -> CallItem | None:
        return self._items.get(call_id)

    def banner(self) -> str:
        """Texto do banner de call waiting (vazio se não há)."""
        waiting = self.waiting_calls
        if not waiting:
            return ""
        first = waiting[0]
        text = formatting.waiting_banner(first.remote_name, first.remote_number, first.account_label)
        if len(waiting) > 1:
            text += f" (+{len(waiting) - 1})"
        return text

    def __len__(self) -> int:
        return len(self._items)


# ---------------------------------------------------------------- discador e abas
TABS: tuple[tuple[str, str], ...] = (("dial", "Discador"), ("history", "Histórico"), ("contacts", "Contatos"))


def tab_for_index(index: int) -> str | None:
    """Chave da aba (``dial``/``history``/``contacts``) ou ``None`` se o índice não existe."""
    return TABS[index][0] if 0 <= index < len(TABS) else None


class DialpadModel:
    """Regras do campo do número (sem Tk). O campo aceita qualquer texto, até ``MAX_LEN`` caracteres."""

    KEYS: tuple[str, ...] = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#")
    MAX_LEN = 20

    @classmethod
    def clamp(cls, text: str) -> str:
        return text[: cls.MAX_LEN]

    @staticmethod
    def can_call(text: str) -> bool:
        return bool(text.strip())

    @classmethod
    def press(cls, text: str, key: str) -> str:
        return cls.clamp(text + key)

    @staticmethod
    def backspace(text: str) -> str:
        return text[:-1]


# ---------------------------------------------------------------- contas


@dataclass
class AccountRow:
    account: Account
    state: RegState = RegState.UNREGISTERED
    code: int | None = None
    reason: str = ""
    has_password: bool = False
    is_default: bool = False
    active_calls: int = 0

    @property
    def account_id(self) -> str:
        return self.account.id

    @property
    def label(self) -> str:
        a = self.account
        return formatting.account_label_of(a.label, a.username, a.domain, a.server)

    @property
    def endpoint(self) -> str:
        a = self.account
        return formatting.account_endpoint(a.username, a.domain, a.server)

    @property
    def state_text(self) -> str:
        if not self.account.enabled:
            return "Desabilitada"
        text = formatting.reg_state_text(self.state)
        if self.state == RegState.FAILED and self.reason:
            text += f": {self.reason}"
        return text

    @property
    def color_key(self) -> str:
        return formatting.reg_chip_color(self.state, self.account.enabled)

    @property
    def can_register(self) -> bool:
        """Clique no chip registra: conta habilitada e ainda não registrada nem registrando."""
        return self.account.enabled and self.state in (RegState.UNREGISTERED, RegState.FAILED, RegState.UNREGISTERING)

    @property
    def chip_hint(self) -> str:
        """Dica do chip (tooltip): o que o clique faz."""
        if not self.account.enabled:
            return "Conta desabilitada (menu Contas)"
        if self.state == RegState.REGISTERED:
            return "Conta registrada"
        if self.state == RegState.REGISTERING:
            return "Registrando..."
        return "Clique para registrar esta conta"


@dataclass
class AccountsViewModel:
    """Estado de registro por conta (ordem da lista de contas)."""

    rows: list[AccountRow] = field(default_factory=list)

    def load(self, accounts: list[Account], statuses: Iterable[AccountStatus]) -> None:
        by_id = {s.account_id: s for s in statuses}
        rows: list[AccountRow] = []
        for acc in accounts:
            st = by_id.get(acc.id)
            row = AccountRow(account=acc)
            if st is not None:
                row.state, row.code, row.reason = st.state, st.code, st.reason
                row.has_password, row.is_default = st.has_password, st.is_default
                row.active_calls = st.active_calls
            rows.append(row)
        self.rows = rows

    def apply(self, event: object) -> bool:
        """Aplica ``RegistrationChanged``. ``AccountsChanged`` exige ``load`` (a UI relê a API)."""
        if isinstance(event, RegistrationChanged):
            row = self.get(event.account_id)
            if row is None:
                return False
            row.state, row.code, row.reason = event.state, event.code, event.reason
            return True
        return False

    def get(self, account_id: str) -> AccountRow | None:
        for row in self.rows:
            if row.account.id == account_id:
                return row
        return None

    def enabled_rows(self) -> list[AccountRow]:
        return [r for r in self.rows if r.account.enabled]
