"""UI da transferência cega: viewmodel/formatting/tema (sem Tk), paridade do serviço demo (sem Tk) e diálogo/painel
(com Tk: precisam de DISPLAY; sem ele são pulados com mensagem, o resto roda)."""

from __future__ import annotations

import os
import queue
import time
import unittest
from unittest import mock

try:
    import tkinter as tk
    from tkinter import ttk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

from softphone.core.events import CallStateChanged, TransferFailed
from softphone.domain.enums import CallState, Direction, EndReason
from softphone.ui import formatting, theme
from softphone.ui import viewmodel as vm
from tests.helpers import wait_until

S = CallState
HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None
SKIP = "sem DISPLAY/Tk: testes de diálogo/painel de transferência ignorados"


def ev(cid="c1", state=S.CONNECTED, **kw):
    kw.setdefault("is_active", True)
    return CallStateChanged(account_id="acc", call_id=cid, state=state, direction=Direction.OUT,
                            remote_number="100", remote_name="", **kw)


def acts(item):
    return [(b.action, b.enabled) for b in vm.button_states(item)]


# ---------------------------------------------------------------- viewmodel (sem Tk)
class TransferButtonsTest(unittest.TestCase):
    def item(self, state, **kw):
        return vm.CallItem(call_id="c", state=state, **kw)

    def test_connected_order_and_labels(self):
        bs = vm.button_states(self.item(S.CONNECTED, is_active=True))
        self.assertEqual([b.action for b in bs], [vm.MUTE, vm.HOLD, vm.TRANSFER, vm.HANGUP])
        self.assertEqual(bs[2].label, "Transferir...")

    def test_held_order(self):
        bs = vm.button_states(self.item(S.HELD))
        self.assertEqual([b.action for b in bs], [vm.RESUME, vm.TRANSFER, vm.HANGUP])
        self.assertEqual(bs[1].label, "Transferir...")

    def test_connected_in_progress_disables_everything_but_hangup(self):
        for st in ("REQUESTED", "ACCEPTED"):
            it = self.item(S.CONNECTED, is_active=True, transfer_state=st)
            self.assertEqual(acts(it), [(vm.MUTE, False), (vm.HOLD, False), (vm.TRANSFER, False), (vm.HANGUP, True)])
            self.assertEqual(vm.button_states(it)[2].label, "Transferindo...")

    def test_held_in_progress_blocks_resume(self):
        it = self.item(S.HELD, transfer_state="ACCEPTED")
        self.assertEqual(acts(it), [(vm.RESUME, False), (vm.TRANSFER, False), (vm.HANGUP, True)])

    def test_hangup_always_enabled_while_transferring(self):
        for st in (S.CONNECTED, S.HELD):
            for ts in ("", "REQUESTED", "ACCEPTED"):
                b = vm.button_states(self.item(st, transfer_state=ts))
                self.assertTrue(b[-1].enabled and b[-1].action == vm.HANGUP)

    def test_not_offered_before_connection_or_on_incoming(self):
        for st in (S.INCOMING, S.DIALING, S.RINGING, S.ANSWERING):
            self.assertNotIn(vm.TRANSFER, [b.action for b in vm.button_states(self.item(st))])

    def test_transfer_unavailable_when_not_active_connected(self):
        self.assertEqual(acts(self.item(S.CONNECTED, is_active=False))[2], (vm.TRANSFER, False))

    def test_pending_resume_hint_unchanged(self):
        b = vm.button_states(self.item(S.HELD, resume_blocked=True))[0]
        self.assertFalse(b.enabled)
        self.assertTrue(b.hint)


class TransferViewModelTest(unittest.TestCase):
    def test_apply_copies_transfer_fields(self):
        v = vm.CallsViewModel()
        v.apply(ev(transfer_state="REQUESTED", transfer_target="sip:200@x"))
        it = v.get("c1")
        self.assertTrue(it.transferring)
        self.assertEqual((it.transfer_state, it.transfer_target), ("REQUESTED", "sip:200@x"))
        v.apply(ev(transfer_state="ACCEPTED", transfer_target="sip:200@x", transfer_detail="180 Ringing"))
        self.assertEqual(v.get("c1").transfer_detail, "180 Ringing")
        self.assertIn("180 Ringing", v.get("c1").transfer_text)

    def test_apply_clears_when_failed(self):
        v = vm.CallsViewModel()
        v.apply(ev(transfer_state="ACCEPTED", transfer_target="sip:200@x"))
        v.apply(ev())
        it = v.get("c1")
        self.assertFalse(it.transferring)
        self.assertEqual((it.transfer_target, it.transfer_text), ("", ""))

    def test_ended_transferred_removes_row(self):
        v = vm.CallsViewModel()
        v.apply(ev(transfer_state="ACCEPTED"))
        v.apply(ev(state=S.ENDED, is_active=False, end_reason=EndReason.TRANSFERRED))
        self.assertIsNone(v.get("c1"))


class TransferModelTest(unittest.TestCase):
    def test_valid(self):
        for t in ("200", "sip:bob@example.com", "bob@example.com", "+55 11 99999-0000"):
            self.assertEqual(vm.TransferModel.validate(t), "", t)

    def test_invalid_messages_in_portuguese(self):
        for t in ("", "   ", "a\r\nb", "<x>", "x" * 400, "sip:"):
            msg = vm.TransferModel.validate(t)
            self.assertTrue(msg, repr(t))
            self.assertNotIn("Error", msg)

    def test_none_does_not_raise(self):
        self.assertTrue(vm.TransferModel.validate(None))  # type: ignore[arg-type]


class TransferFormattingTest(unittest.TestCase):
    def test_end_reason_text(self):
        self.assertEqual(formatting.END_REASON_TEXT["TRANSFERRED"], "Transferida")

    def test_status_text(self):
        f = formatting.transfer_status_text
        self.assertEqual(f(""), "")
        self.assertEqual(f("", "sip:200@x", "180 Ringing"), "")
        self.assertEqual(f("REQUESTED", "200"), "Transferindo para 200...")
        self.assertEqual(f("REQUESTED"), "Transferindo...")
        self.assertEqual(f("ACCEPTED", "200"), "Transferindo para 200...")
        self.assertEqual(f("ACCEPTED", "200", "180 Ringing"), "Transferindo para 200: 180 Ringing")
        self.assertEqual(f("REQUESTED", "  ", ""), "Transferindo...")


class TransferThemeTest(unittest.TestCase):
    def test_error_text_readable_in_both_palettes_for_dialog_surface(self):
        for scheme in (theme.LIGHT, theme.DARK):
            p = theme.palette_for(scheme)
            self.assertGreaterEqual(theme.contrast(p.danger_text, p.bg), 4.5, scheme)

    def test_dialog_module_has_no_own_colors(self):
        import re
        from pathlib import Path

        src = Path(__file__).resolve().parents[1].joinpath("softphone", "ui", "transfer_dialog.py").read_text()
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", src))
        self.assertIsNone(re.search(r"(foreground|background|fg|bg)\s*=\s*[\"']", src))


# ---------------------------------------------------------------- serviço demo (sem Tk): paridade com o núcleo
class DemoServiceTransferTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        self.api = FakeSoftphoneService(speed=50.0, autoplay=False)
        self.api.start()
        self.addCleanup(self.api.stop)
        self.seen: list = []

    def pump(self):
        while True:
            try:
                self.seen.append(self.api.events.get_nowait())
            except queue.Empty:
                return

    def wait(self, pred, msg):
        def cond():
            self.pump()
            return next((e for e in self.seen if pred(e)), None)

        return wait_until(cond, 3.0, msg=msg)

    def connect(self):
        cid = self.api.call("1002")
        self.wait(lambda e: isinstance(e, CallStateChanged) and e.call_id == cid and e.state is S.CONNECTED, "conectou")
        return cid

    def test_success_sequence(self):
        cid = self.connect()
        self.api.transfer(cid, "200")
        self.wait(lambda e: isinstance(e, CallStateChanged) and e.transfer_state == "REQUESTED", "REQUESTED")
        acc = self.wait(lambda e: isinstance(e, CallStateChanged) and e.transfer_state == "ACCEPTED", "ACCEPTED")
        self.assertEqual(acc.transfer_detail, "180 Ringing")
        end = self.wait(lambda e: isinstance(e, CallStateChanged) and e.state is S.ENDED, "ENDED")
        self.assertEqual(end.end_reason, EndReason.TRANSFERRED)
        self.assertEqual([e for e in self.seen if isinstance(e, TransferFailed)], [])

    def test_999_declines_and_call_continues(self):
        cid = self.connect()
        self.api.transfer(cid, "999")
        tf = self.wait(lambda e: isinstance(e, TransferFailed), "TransferFailed")
        self.assertEqual((tf.code, tf.reason), (603, "603 Decline"))
        self.assertEqual(tf.call_id, cid)
        calls = {c.call_id: c for c in self.api.list_calls()}
        self.assertEqual(calls[cid].state, S.CONNECTED)
        self.assertEqual(calls[cid].transfer_state, "")

    def test_invalid_and_unknown_and_duplicate(self):
        cid = self.connect()
        self.api.transfer(cid, "a\r\nb")
        self.api.transfer("nope", "200")
        self.wait(lambda e: isinstance(e, TransferFailed) and e.call_id == "nope", "desconhecida")
        self.api.transfer(cid, "200")
        self.api.transfer(cid, "300")
        self.wait(lambda e: isinstance(e, TransferFailed) and "andamento" in e.reason, "duplicada")
        fails = [e for e in self.seen if isinstance(e, TransferFailed)]
        self.assertGreaterEqual(len(fails), 3)


# ---------------------------------------------------------------- diálogo e painel (Tk)
class _TkBase(unittest.TestCase):
    def make_root(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root = root
        root.deiconify()  # um Toplevel transient de uma raiz oculta também fica oculto e não recebe teclado
        root.update()
        if not root.winfo_viewable():
            root.destroy()
            self.skipTest("a janela não foi mapeada neste X")
        return root

    def pump(self, cond=None, timeout=3.0):
        if cond is None:  # só esvazia a fila de eventos, sem esperar o timeout inteiro
            for _ in range(5):
                self.root.update()
                time.sleep(0.01)
            return True
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if cond is not None and cond():
                return True
            time.sleep(0.01)
        if cond is not None:
            self.fail("timeout esperando a UI")
        return True


class FakeApi:
    def __init__(self):
        self.transfers: list[tuple[str, str]] = []
        self.hangups: list[str] = []

    def transfer(self, call_id, target):
        self.transfers.append((call_id, target))

    def hangup(self, call_id):
        self.hangups.append(call_id)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class TransferDialogTest(_TkBase):
    def setUp(self):
        from softphone.ui.transfer_dialog import TransferDialog

        self.make_root()
        self.addCleanup(self._destroy)
        theme.apply(self.root, "dark")
        self.api = FakeApi()
        self.item = vm.CallItem(call_id="c1", state=S.CONNECTED, remote_number="100", remote_name="Ana", is_active=True)
        self.dlg = TransferDialog(self.root, self.api, self.item)
        self.pump()

    def _destroy(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def alive(self):
        return bool(self.dlg.winfo_exists())

    def test_title_and_initial_state(self):
        self.assertEqual(self.dlg.title(), "Transferir chamada")
        self.assertEqual(self.dlg.error.cget("text"), "")
        self.assertEqual(self.dlg.call_id, "c1")
        self.assertFalse(self.dlg.submitted)

    def test_empty_submit_shows_error_and_stays_open(self):
        self.dlg.submit()
        self.assertTrue(self.dlg.error.cget("text"))
        self.assertTrue(self.alive())
        self.assertEqual(self.api.transfers, [])

    def test_invalid_submit_shows_error(self):
        self.dlg.target.set("<x>")
        self.dlg.submit()
        self.assertTrue(self.dlg.error.cget("text"))
        self.assertEqual(self.api.transfers, [])
        self.assertFalse(self.dlg.submitted)

    def test_valid_submit_calls_api_once_and_closes(self):
        self.dlg.target.set("  200  ")
        self.dlg.submit()
        self.assertEqual(self.api.transfers, [("c1", "200")])
        self.assertTrue(self.dlg.submitted)
        self.pump()
        self.assertFalse(self.alive())

    def test_enter_submits(self):
        self.dlg.target.set("300")
        self.dlg.entry.focus_force()
        self.pump()
        self.assertEqual(self.dlg.focus_get(), self.dlg.entry)
        self.dlg.entry.event_generate("<Return>")
        self.pump()
        self.assertEqual(self.api.transfers, [("c1", "300")])

    def test_escape_closes_without_transfer_or_hangup(self):
        self.dlg.target.set("300")
        self.dlg.entry.focus_force()
        self.pump()
        self.assertEqual(self.dlg.focus_get(), self.dlg.entry)
        self.dlg.entry.event_generate("<Escape>")
        self.pump()
        self.assertFalse(self.alive())
        self.assertEqual(self.api.transfers, [])
        self.assertEqual(self.api.hangups, [])

    def test_escape_binding_does_not_reach_main_window_bindtags(self):
        # a janela principal liga <Escape> a "desligar a chamada ativa": o diálogo não pode herdá-lo
        self.assertNotIn(str(self.root), self.dlg.entry.bindtags())
        self.assertIn(str(self.dlg), self.dlg.entry.bindtags())
        self.assertTrue(self.dlg.bind("<Escape>"))

    def _button(self, text):
        stack = [self.dlg]
        while stack:
            w = stack.pop()
            stack.extend(w.winfo_children())
            try:
                if str(w.cget("text")) == text and hasattr(w, "invoke"):
                    return w
            except tk.TclError:
                pass
        self.fail(f"botão {text!r} não encontrado")

    def test_cancel_button_closes_without_transfer(self):
        self.dlg.target.set("300")
        self._button("Cancelar").invoke()
        self.pump()
        self.assertFalse(self.alive())
        self.assertEqual(self.api.transfers, [])

    def test_transferir_button_submits(self):
        self.dlg.target.set("300")
        self._button("Transferir").invoke()
        self.assertEqual(self.api.transfers, [("c1", "300")])

    def test_close_ended_closes_without_sending_and_is_idempotent(self):
        self.dlg.target.set("300")
        self.dlg.close_ended()
        self.pump()
        self.assertFalse(self.alive())
        self.assertEqual(self.api.transfers, [])
        self.dlg.close_ended()  # já destruído: não levanta

    def test_error_label_uses_theme_color_and_follows_live_theme(self):
        st = ttk.Style(self.root)
        self.assertEqual(self.dlg.error.cget("style"), "Error.TLabel")
        self.assertEqual(str(st.lookup("Error.TLabel", "foreground")), theme.palette_for("dark").danger_text)
        self.assertEqual(str(self.dlg.cget("background")), theme.palette_for("dark").bg)
        self.assertTrue(theme.reapply(self.root, "light"))
        self.pump()
        self.assertEqual(str(st.lookup("Error.TLabel", "foreground")), theme.palette_for("light").danger_text)
        self.assertEqual(str(self.dlg.cget("background")), theme.palette_for("light").bg)
        self.assertTrue(self.alive())
        self.dlg.target.set("x")
        self.dlg.submit()  # continua funcional depois da troca de tema
        self.assertEqual(self.api.transfers, [("c1", "x")])


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class TransferThroughAppTest(_TkBase):
    """Janela principal + serviço demo: botão Transferir, um diálogo por vez, Esc, chamada que acaba."""

    def setUp(self):
        from softphone.ui.app import SoftphoneApp
        from softphone.ui.dev_fake import FakeSoftphoneService

        self.make_root()
        self.api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.api.start()
        self.app = SoftphoneApp(self.root, self.api, demo=True)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.app.close()
        except tk.TclError:
            pass

    def connect(self, number="1002"):
        self.app.place_call(number)
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is S.CONNECTED)
        self.pump()
        return self.app.calls_vm.active.call_id

    def dialogs(self):
        return [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]

    def open_dialog(self):
        row = next(iter(self.app.calls_panel.rows().values()))
        row.invoke("transfer")
        self.pump()
        dlgs = self.dialogs()
        self.assertEqual(len(dlgs), 1)
        return dlgs[0]

    def status_text(self):
        return str(self.app.status_bar._message.cget("text"))

    def test_transfer_button_opens_single_dialog(self):
        self.connect()
        d1 = self.open_dialog()
        row = next(iter(self.app.calls_panel.rows().values()))
        row.invoke("transfer")  # segundo clique: não abre outro
        self.pump()
        self.assertEqual(self.dialogs(), [d1])

    def test_escape_in_dialog_does_not_hang_up_call(self):
        cid = self.connect()
        calls = []
        orig = self.api.hangup
        self.api.hangup = lambda call_id: (calls.append(call_id), orig(call_id))[1]
        dlg = self.open_dialog()
        dlg.entry.focus_force()
        self.pump()
        self.assertEqual(dlg.focus_get(), dlg.entry)
        dlg.entry.event_generate("<Escape>")
        self.pump()
        self.assertFalse(dlg.winfo_exists())
        self.assertEqual(calls, [])
        self.assertEqual(self.app.calls_vm.get(cid).state, S.CONNECTED)

    def test_success_flow_status_and_row_text(self):
        cid = self.connect()
        dlg = self.open_dialog()
        dlg.target.set("1003")
        dlg.submit()
        self.pump(lambda: self.app.calls_vm.get(cid) is not None and self.app.calls_vm.get(cid).transferring)
        row = self.app.calls_panel.rows().get(cid)
        if row is not None:
            self.assertEqual([a for a, e in row.button_actions if a == "transfer"], ["transfer"])
        self.pump(lambda: self.app.calls_vm.get(cid) is None, timeout=5.0)
        self.pump(lambda: "transferida" in self.status_text().lower())
        self.assertIn("1003", self.status_text())

    def test_declined_target_reports_failure_and_keeps_call(self):
        cid = self.connect()
        dlg = self.open_dialog()
        dlg.target.set("999")
        dlg.submit()
        self.pump(lambda: "falhou" in self.status_text())
        self.assertIn("603", self.status_text())
        self.pump(lambda: not self.app.calls_vm.get(cid).transferring)
        self.assertEqual(self.app.calls_vm.get(cid).state, S.CONNECTED)

    def test_dialog_closes_if_call_ends(self):
        cid = self.connect()
        dlg = self.open_dialog()
        self.api.hangup(cid)
        self.pump(lambda: self.app.calls_vm.get(cid) is None)
        self.pump(lambda: not dlg.winfo_exists())

    def test_held_call_also_offers_transfer(self):
        cid = self.connect()
        self.api.set_hold(cid, True)
        self.pump(lambda: self.app.calls_vm.get(cid).state is S.HELD)
        self.pump()
        row = self.app.calls_panel.rows()[cid]
        self.assertIn("transfer", [a for a, _ in row.button_actions])
        self.open_dialog()

    def test_main_window_close_with_dialog_open_is_clean(self):
        self.connect()
        self.open_dialog()
        self.app.close()  # não levanta TclError


if __name__ == "__main__":
    unittest.main()
