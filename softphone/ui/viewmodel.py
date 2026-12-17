"""Modelos de visão puros (sem Tk): linhas de chamadas, botões e estado das contas."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from softphone.config.models import Account
from softphone.core.api import AccountStatus
from softphone.core.events import (
    AudioLevels,
    CallStateChanged,
    IncomingCall,
    RegistrationChanged,
)
from softphone.domain.enums import CallState, Direction, RegState
from softphone.domain.transfer import TransferTargetError, normalize_refer_target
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
TRANSFER = "transfer"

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
    transfer_state: str = ""  # "", "REQUESTED" ou "ACCEPTED" (transferência cega em andamento)
    transfer_target: str = ""
    transfer_detail: str = ""
    seq: int = 0

    @property
    def transferring(self) -> bool:
        return bool(self.transfer_state)

    @property
    def transfer_text(self) -> str:
        return formatting.transfer_status_text(self.transfer_state, self.transfer_target, self.transfer_detail)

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


def _transfer_spec(item: CallItem, enabled: bool = True) -> ButtonSpec:
    if item.transferring:
        return ButtonSpec(TRANSFER, "Transferindo...", enabled=False)
    return ButtonSpec(TRANSFER, "Transferir...", enabled=enabled)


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
        busy = item.transferring
        return [
            ButtonSpec(MUTE, "Ativar som" if item.muted else "Mudo", enabled=active and not busy),
            ButtonSpec(HOLD, "Espera", enabled=active and not busy),
            _transfer_spec(item, active),
            ButtonSpec(HANGUP, "Desligar"),
        ]
    if state == CallState.HELD:
        hint = "Termine ou cancele a chamada atual" if item.resume_blocked else ""
        return [
            ButtonSpec(
                RESUME,
                "Retomar",
                enabled=not item.resume_blocked and not item.transferring,
                emphasized=item.attention,
                hint=hint,
            ),
            _transfer_spec(item),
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
            item.transfer_state = event.transfer_state
            item.transfer_target = event.transfer_target
            item.transfer_detail = event.transfer_detail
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


class TransferModel:
    """Regras do diálogo de transferência cega (sem Tk). A normalização final é do núcleo (``api.transfer``)."""

    @staticmethod
    def validate(text: str) -> str:
        """Mensagem de erro em pt-BR, ou ``""`` se o destino é aceitável."""
        try:
            normalize_refer_target(text, "exemplo.invalid")
        except TransferTargetError as exc:
            return str(exc)
        return ""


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
    path: str = ""
    path_note: str = ""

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
        elif self.state == RegState.REGISTERED:
            suffix = formatting.reg_path_text(self.path, fallback=bool(self.path_note))
            if suffix:
                text += f" · {suffix}"
        elif self.state == RegState.REGISTERING and self.path == "ws":
            text = f"Registrando · {formatting.reg_path_text('ws')}..."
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
            hint = "Conta registrada"
            if self.path_note:
                hint += f" ({self.path_note})"
            elif self.path:
                hint += f" via {formatting.reg_path_text(self.path)}"
            return hint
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
                row.path, row.path_note = getattr(st, "path", ""), getattr(st, "path_note", "")
            rows.append(row)
        self.rows = rows

    def apply(self, event: object) -> bool:
        """Aplica ``RegistrationChanged``. ``AccountsChanged`` exige ``load`` (a UI relê a API)."""
        if isinstance(event, RegistrationChanged):
            row = self.get(event.account_id)
            if row is None:
                return False
            row.state, row.code, row.reason = event.state, event.code, event.reason
            row.path, row.path_note = getattr(event, "path", ""), getattr(event, "path_note", "")
            return True
        return False

    def get(self, account_id: str) -> AccountRow | None:
        for row in self.rows:
            if row.account.id == account_id:
                return row
        return None

    def enabled_rows(self) -> list[AccountRow]:
        return [r for r in self.rows if r.account.enabled]


class AudioLevelsModel:
    """Volume e mudo de som ("output") e microfone ("input") na aba Discador (sem Tk).

    A UI é otimista: ``set_volume``/``set_muted`` mudam o estado local na hora; ``apply_event`` confirma com o
    ``AudioLevelsChanged`` da API. O núcleo só emite o evento quando o valor muda, então durante o arrasto (e até
    chegar o eco do último valor enviado) os ecos antigos do volume são ignorados, senão o slider pularia para trás."""

    DIRECTIONS = ("output", "input")
    LABELS = {"output": "Som", "input": "Microfone"}
    _OF = {"output": "do som", "input": "do microfone"}  # "Silenciar o som" / "o microfone"
    _THE = {"output": "o som", "input": "o microfone"}
    STEP = 5
    PAGE = 10
    NO_AUDIO = "Sem áudio"
    NO_AUDIO_HINT = "Nenhum dispositivo de áudio disponível. Escolha um em Ferramentas > Configurações."

    def __init__(self, levels: AudioLevels | None = None, *, available: bool = True) -> None:
        self.available = available
        self._volume = {"output": 100, "input": 100}
        self._muted = {"output": False, "input": False}
        self._confirmed = dict(self._volume)
        self._dragging = {"output": False, "input": False}
        self._expect: dict[str, int | None] = {"output": None, "input": None}
        self._confirmed_muted = dict(self._muted)
        self._expect_muted: dict[str, bool | None] = {"output": None, "input": None}
        if levels is not None:
            self._load(levels)

    # ---- valores
    @staticmethod
    def clamp(value: float) -> int:
        """Inteiro de 0 a 100 (sem passar de 100%)."""
        return max(0, min(100, int(round(value))))

    @classmethod
    def step(cls, current: int, key: str) -> int | None:
        """Novo valor para uma tecla do slider (setas ±5, PageUp/PageDown ±10, Home 0, End 100); ``None`` se não é do slider."""
        delta = {
            "Left": -cls.STEP, "Down": -cls.STEP, "Right": cls.STEP, "Up": cls.STEP,
            "Prior": cls.PAGE, "Next": -cls.PAGE,
        }
        if key == "Home":
            return 0
        if key == "End":
            return 100
        if key in delta:
            return cls.clamp(current + delta[key])
        return None

    @classmethod
    def wheel_step(cls, current: int, direction: int) -> int:
        """Roda do mouse: ``direction`` > 0 sobe, < 0 desce, ±5."""
        return cls.clamp(current + (cls.STEP if direction > 0 else -cls.STEP))

    def _check(self, direction: str) -> None:
        if direction not in self.DIRECTIONS:
            raise ValueError(f"direção inválida: {direction!r}")

    def _load(self, levels: AudioLevels) -> None:
        self._volume.update(output=self.clamp(levels.output_volume), input=self.clamp(levels.input_volume))
        self._confirmed.update(self._volume)
        self._muted.update(output=bool(levels.output_muted), input=bool(levels.input_muted))
        self._confirmed_muted.update(self._muted)

    @property
    def levels(self) -> AudioLevels:
        return AudioLevels(self._volume["output"], self._volume["input"], self._muted["output"], self._muted["input"])

    def volume(self, direction: str) -> int:
        self._check(direction)
        return self._volume[direction]

    def muted(self, direction: str) -> bool:
        self._check(direction)
        return self._muted[direction]

    def dragging(self, direction: str) -> bool:
        return self._dragging[direction]

    # ---- ações do usuário
    def set_volume(self, direction: str, percent: float, *, commit: bool) -> int:
        """Valor limitado a 0-100 que deve ir para a API. ``commit=False`` é um passo do arrasto."""
        self._check(direction)
        value = self.clamp(percent)
        self._volume[direction] = value
        if commit:
            self._dragging[direction] = False
            self._expect[direction] = value if value != self._confirmed[direction] else None
        else:
            self._dragging[direction] = True
            self._expect[direction] = None
        return value

    def set_muted(self, direction: str, on: bool) -> bool:
        self._check(direction)
        self._muted[direction] = bool(on)
        self._expect_muted[direction] = self._muted[direction] if self._muted[direction] != self._confirmed_muted[direction] else None
        return self._muted[direction]

    def resync(self, levels: AudioLevels) -> bool:
        """Volta ao estado real da API (p. ex. depois de um valor recusado): descarta arrasto e ecos esperados."""
        before = (dict(self._volume), dict(self._muted))
        self._dragging.update(output=False, input=False)
        self._expect.update(output=None, input=None)
        self._expect_muted.update(output=None, input=None)
        self._load(levels)
        self._confirmed_muted.update(self._muted)
        return before != (self._volume, self._muted)

    def toggled(self, direction: str) -> bool:
        """Valor do mudo depois de alternar (não altera o estado)."""
        return not self.muted(direction)

    def apply_event(self, levels: AudioLevels) -> bool:
        """Confirma com o ``AudioLevelsChanged``; devolve ``True`` se algo visível mudou."""
        before = (dict(self._volume), dict(self._muted))
        for d, vol, mute in (
            ("output", levels.output_volume, levels.output_muted),
            ("input", levels.input_volume, levels.input_muted),
        ):
            vol = self.clamp(vol)
            self._confirmed[d] = vol
            self._confirmed_muted[d] = bool(mute)
            expect_mute = self._expect_muted[d]
            if expect_mute is None or bool(mute) == expect_mute:
                self._expect_muted[d] = None
                self._muted[d] = bool(mute)  # senão: eco atrasado de um mudo anterior ao último clique
            if self._dragging[d]:
                continue  # o usuário manda: ecos do arrasto não mexem no slider
            expect = self._expect[d]
            if expect is not None and vol != expect:
                continue  # eco atrasado de um valor anterior ao último enviado
            self._expect[d] = None
            self._volume[d] = vol
        return before != (self._volume, self._muted)

    # ---- textos
    def label(self, direction: str) -> str:
        self._check(direction)
        return self.LABELS[direction]

    def percent_text(self, direction: str) -> str:
        """Valor ao lado do slider: ``80%``, ``Mudo`` ou ``Sem áudio``."""
        self._check(direction)
        if not self.available:
            return self.NO_AUDIO
        return "Mudo" if self._muted[direction] else f"{self._volume[direction]}%"

    def slider_text(self, direction: str) -> str:
        """Rótulo acessível do slider: ``Som, 80%`` / ``Som, mudo`` / ``Som, sem áudio``."""
        self._check(direction)
        name = self.LABELS[direction]
        if not self.available:
            return f"{name}, sem áudio"
        return f"{name}, mudo" if self._muted[direction] else f"{name}, {self._volume[direction]}%"

    def mute_text(self, direction: str) -> str:
        """Rótulo acessível do botão de mudo (estado em texto): ``Som, mudo`` / ``Som, ativo``."""
        self._check(direction)
        name = self.LABELS[direction]
        if not self.available:
            return f"{name}, sem áudio"
        return f"{name}, mudo" if self._muted[direction] else f"{name}, ativo"

    def mute_hint(self, direction: str) -> str:
        """Dica do botão de mudo: ``Silenciar o som`` / ``Ativar o som``."""
        self._check(direction)
        if not self.available:
            return self.NO_AUDIO_HINT
        verb = "Ativar" if self._muted[direction] else "Silenciar"
        return f"{verb} {self._THE[direction]}"

    def slider_hint(self, direction: str) -> str:
        self._check(direction)
        if not self.available:
            return self.NO_AUDIO_HINT
        return f"Volume {self._OF[direction]}: setas ajustam de 5 em 5, Home e End vão ao mínimo e ao máximo"
