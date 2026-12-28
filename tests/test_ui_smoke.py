"""Smoke da UI Tk com o serviço de demonstração (spec v2, §11.3). Só roda com DISPLAY; a janela fica oculta.

Nenhuma rede, nenhum áudio, nenhum chaveiro: ``FakeSoftphoneService`` é todo em memória/tempfile. Cada teste fecha
a aplicação por ``app.close()`` (que destrói a janela) e agenda tudo por ``after``/``update`` sem ``mainloop``.
"""

from __future__ import annotations

import os
import time
import unittest
from unittest import mock

try:
    import tkinter as tk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]

from softphone.domain.enums import CallState
from softphone.ui.tray import TrayIcon
from tests.helpers import app_threads, wait_until

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None


class FakeTray(TrayIcon):
    """Bandeja falsa: registra as chamadas; ``active`` liga com ``start``."""

    def __init__(self, start_ok: bool = True) -> None:
        self.start_ok = start_ok
        self.active = False
        self.statuses: list[tuple] = []
        self.balloons: list[tuple] = []
        self.stops = 0
        self.on_show = self.on_quit = None

    def start(self, root, *, on_show, on_quit, tooltip, icon_state=None) -> bool:
        self.on_show, self.on_quit = on_show, on_quit
        self.statuses.append((tooltip, icon_state))
        self.active = self.start_ok
        return self.start_ok

    def set_status(self, tooltip, state=None) -> None:
        self.statuses.append((tooltip, state))

    def balloon(self, title, text) -> None:
        self.balloons.append((title, text))

    def stop(self) -> None:
        self.stops += 1
        self.active = False


@unittest.skipUnless(HAS_DISPLAY, "sem DISPLAY/Tk: smoke de UI ignorado")
class UiSmokeTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui.app import SoftphoneApp
        from softphone.ui.dev_fake import FakeSoftphoneService

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        self.api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.api.start()
        self.app = SoftphoneApp(self.root, self.api, demo=True)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.app.close()
        except tk.TclError:
            pass

    def pump(self, cond=None, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if cond is not None and cond():
                return True
            time.sleep(0.01)
        if cond is not None:
            self.fail("timeout esperando a UI")
        return True

    def rows(self):
        return list(self.app.calls_panel.rows().values())

    def test_builds_with_demo_accounts_and_tabs(self):
        self.pump()
        self.assertEqual(len(self.app.accounts_vm.rows), 2)
        self.assertEqual([self.app.notebook.tab(i, "text") for i in range(3)], ["Discador", "Histórico", "Contatos"])
        self.assertIn("demonstração", self.root.title())

    def test_outgoing_call_flow_through_ui(self):
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.pump()
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        actions = dict(rows[0].button_actions)
        self.assertEqual(set(actions), {"mute", "hold", "transfer", "hangup"})
        self.assertTrue(all(actions.values()))
        rows[0].invoke("hold")
        self.pump(lambda: self.app.calls_vm.rows and self.app.calls_vm.rows[0].state is CallState.HELD)
        self.assertTrue(self.app.calls_vm.rows[0].attention)  # sem ativa: "Retomar" destacado
        self.assertEqual([a for a, _ in self.rows()[0].button_actions], ["resume", "transfer", "hangup"])
        self.rows()[0].invoke("hangup")
        self.pump(lambda: len(self.app.calls_vm) == 0)

    def test_incoming_while_connected_shows_waiting_banner_and_three_buttons(self):
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.api.simulate_incoming("3000", "Maria")
        self.pump(lambda: len(self.app.calls_vm.waiting_calls) == 1)
        self.assertIn("Maria", self.app.calls_vm.banner())
        waiting = self.app.calls_vm.waiting_calls[0]
        self.pump()
        row = self.app.calls_panel.rows()[waiting.call_id]
        self.assertEqual([a for a, _ in row.button_actions], ["answer_hold", "answer_end", "reject"])

    def test_limit_failure_shows_message_not_crash(self):
        s = self.api.get_app_settings()
        s.max_calls = 1
        self.api.set_app_settings(s)
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.app.place_call("1003")
        self.pump()
        self.assertEqual(len(self.app.calls_vm), 1)

    def test_close_alias_of_quit_app(self):
        self.assertEqual(self.app.close, self.app.quit_app)

    def test_close_stops_service_and_threads(self):
        self.app.close()
        self.assertTrue(self.api._stopped)
        wait_until(lambda: not app_threads(), 2)
        self.app.close()  # idempotente

    # ------------------------------------------------------------ novo layout (discador moderno)
    def connect_call(self):
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.pump(timeout=0.2)

    def show(self):
        """Mapeia a janela (o setUp a deixa oculta): sem isso os widgets não são 'viewable' nem têm tamanho."""
        self.root.deiconify()
        self.root.update()
        self.pump(lambda: self.app.tabs.winfo_width() > 1)

    def key_event(self, widget, keysym):
        """Entrega a tecla ao widget (com foco forçado). ``keysym`` pode ser ``Return`` ou ``Control-Key-2``."""
        self.show()
        widget.focus_force()
        self.root.update()
        widget.event_generate(f"<{keysym}>" if "-" in keysym else f"<KeyPress-{keysym}>")
        self.root.update()

    def test_pill_tabs_show_the_three_labels_and_notebook_tabs_are_hidden(self):
        self.pump(timeout=0.2)
        self.assertEqual(self.app.tabs.labels, ["Discador", "Histórico", "Contatos"])
        self.assertEqual(self.app.tabs.index, 0)
        self.assertEqual(self.app.notebook.cget("style"), "Hidden.TNotebook")
        self.assertIn("Discador", self.app.tabs.text)  # rótulo acessível lista as abas e a selecionada

    def test_calls_panel_hidden_without_calls_and_visible_with_one(self):
        self.show()  # janela escondida não é medida (_fit_height/_update_minsize saem cedo)
        self.assertEqual(self.app.calls_panel.winfo_manager(), "")
        self.connect_call()
        self.assertEqual(self.app.calls_panel.winfo_manager(), "pack")
        # fica acima das abas
        self.assertLess(self.app.calls_panel.winfo_y(), self.app.tabs.winfo_y())
        self.rows()[0].invoke("hangup")
        self.pump(lambda: len(self.app.calls_vm) == 0)
        self.pump(lambda: self.app.calls_panel.winfo_manager() == "")

    def test_pill_click_selects_notebook_tab(self):
        self.show()
        tabs = self.app.tabs
        h = tabs.winfo_height() // 2
        x = tabs.winfo_width() - theme_px(10)  # terceira aba
        tabs.event_generate("<ButtonPress-1>", x=x, y=h)
        tabs.event_generate("<ButtonRelease-1>", x=x, y=h)
        self.pump(lambda: self.app.notebook.index("current") == 2)
        self.assertEqual(tabs.index, 2)

    def test_pill_arrow_keys_move_selection_and_clamp_at_edges(self):
        self.pump(timeout=0.2)
        tabs = self.app.tabs
        self.key_event(tabs, "Right")
        self.assertEqual(self.app.notebook.index("current"), 1)
        self.assertEqual(tabs.index, 1)
        self.key_event(tabs, "Right")
        self.key_event(tabs, "Right")  # já na última: não passa do fim
        self.assertEqual(self.app.notebook.index("current"), 2)
        self.key_event(tabs, "Home")
        self.assertEqual(self.app.notebook.index("current"), 0)
        self.key_event(tabs, "Left")  # já na primeira
        self.assertEqual((tabs.index, self.app.notebook.index("current")), (0, 0))

    def test_ctrl_number_shortcuts_sync_pill_and_notebook(self):
        self.pump(timeout=0.2)
        self.key_event(self.app.dialpad.entry, "Control-Key-2")
        self.pump(lambda: self.app.notebook.index("current") == 1)
        self.assertEqual(self.app.tabs.index, 1)
        self.key_event(self.app.history_view, "Control-Key-3")
        self.pump(lambda: self.app.notebook.index("current") == 2)
        self.assertEqual(self.app.tabs.index, 2)
        self.app.notebook.select(0)  # a pílula acompanha o notebook (fonte de verdade)
        self.pump(lambda: self.app.tabs.index == 0)

    def test_canvas_key_types_digit_when_no_call(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        self.assertEqual(sorted(d.keys), sorted("0123456789*#"))
        d.keys["5"].invoke()
        d.keys["#"].invoke()
        self.assertEqual(d.number.get(), "5#")

    def test_canvas_key_sends_dtmf_instead_of_typing_when_connected(self):
        self.connect_call()
        sent = []
        original = self.api.send_dtmf
        self.api.send_dtmf = lambda cid, digit: (sent.append((cid, digit)), original(cid, digit))[1]
        d = self.app.dialpad
        d.keys["7"].invoke()
        call_id = self.app.calls_vm.active.call_id
        self.assertEqual(sent, [(call_id, "7")])
        self.assertEqual(d.number.get(), "7")  # o tom aparece na tela
        d._call()  # Enter não disca os tons
        self.assertEqual(d.number.get(), "7")
        self.api.hangup(call_id)
        self.pump(lambda: d.number.get() == "")

    def test_typing_sends_dtmf_when_connected(self):
        self.connect_call()
        sent = []
        self.api.send_dtmf = lambda _cid, digit: sent.append(digit)
        d = self.app.dialpad
        for widget, key in ((d.entry, "1"), (d.call_button, "2"), (d.keys["5"], "3")):
            self.key_event(widget, f"KeyPress-{key}")
            self.pump(timeout=0.1)
        self.assertEqual(sent, ["1", "2", "3"])  # um tom por tecla, sem repetir
        self.assertEqual(d.number.get(), "123")

    def test_dtmf_hook_declines_when_no_connected_active_call(self):
        # sem ativa conectada o discador digita no campo em vez de enviar DTMF
        self.api.send_dtmf = lambda *_a: self.fail("DTMF sem chamada conectada")
        self.assertFalse(self.app._dtmf("1"))
        self.app.dialpad.keys["3"].invoke()
        self.assertEqual(self.app.dialpad.number.get(), "3")

    def test_number_field_clamps_to_20_chars(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        d.number.set("1" * 30)
        self.pump(timeout=0.2)
        self.assertEqual(len(d.number.get()), 20)
        d.set_number("9" * 40)
        self.assertEqual(len(d.number.get()), 20)

    def test_call_button_disabled_when_empty_and_keeps_its_text(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        self.assertTrue(d.call_button.disabled)
        self.assertEqual(d.call_button.text, "Ligar")
        d.number.set("1002")
        self.assertFalse(d.call_button.disabled)
        d.number.set("   ")  # só espaços: continua desabilitado
        self.assertTrue(d.call_button.disabled)
        d.number.set("")
        self.assertTrue(d.call_button.disabled)

    def test_disabled_call_button_does_not_place_a_call(self):
        self.pump(timeout=0.2)
        self.app.dialpad.call_button.invoke()
        self.pump(timeout=0.2)
        self.assertEqual(len(self.app.calls_vm), 0)

    def test_enter_in_field_and_space_enter_on_call_button_place_call(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        d.number.set("1002")
        self.key_event(d.entry, "Return")
        self.pump(lambda: len(self.app.calls_vm) == 1)
        self.assertNotIn("1002", d.number.get())  # o número foi consumido (tolera tecla real alheia no X)
        self.api.hangup_all()
        self.pump(lambda: len(self.app.calls_vm) == 0)
        for keysym in ("space", "Return"):
            d.number.set("1003")
            self.key_event(d.call_button, keysym)
            self.pump(lambda: len(self.app.calls_vm) == 1)
            self.api.hangup_all()
            self.pump(lambda: len(self.app.calls_vm) == 0)

    def test_space_and_enter_activate_a_focused_key(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        self.key_event(d.keys["4"], "space")
        self.key_event(d.keys["2"], "Return")
        self.assertEqual(d.number.get(), "42")

    def test_digits_typed_on_a_key_or_call_button_enter_the_number(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        self.key_event(d.keys["1"], "8")
        self.key_event(d.call_button, "numbersign")
        self.assertEqual(d.number.get(), "8#")

    def test_escape_hangs_up_the_active_call(self):
        self.connect_call()
        self.key_event(self.app.dialpad.entry, "Escape")
        self.pump(lambda: len(self.app.calls_vm) == 0)

    def test_escape_without_call_is_harmless(self):
        self.pump(timeout=0.2)
        self.key_event(self.app.dialpad.entry, "Escape")
        self.assertEqual(len(self.app.calls_vm), 0)

    def test_backspace_button_edits_and_state_follows_text(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        self.assertTrue(d.backspace_button.disabled)
        d.number.set("123")
        self.assertFalse(d.backspace_button.disabled)
        d.backspace_button.invoke()
        self.assertEqual(d.number.get(), "12")
        d.backspace_button.invoke()
        d.backspace_button.invoke()
        self.assertEqual(d.number.get(), "")
        self.assertTrue(d.backspace_button.disabled)

    def test_keys_enter_the_tab_order_between_field_and_call_button(self):
        self.show()
        d = self.app.dialpad
        order, w = [], d.entry
        for _ in range(40):
            w = w.tk_focusNext()
            if w is None or w == d.entry:
                break
            order.append(w)
        keys_in_order = [w for w in order if w in d.keys.values()]
        self.assertEqual(keys_in_order, [d.keys[k] for k in "123456789*0#"])
        self.assertIn(d.combo, order)

    def test_disabled_call_button_leaves_tab_order(self):
        self.pump(timeout=0.2)
        d = self.app.dialpad
        self.assertEqual(str(d.call_button.cget("takefocus")), "0")
        d.number.set("1")
        self.assertEqual(str(d.call_button.cget("takefocus")), "1")

    def test_no_literal_hex_in_widget_text_items(self):
        # cores dos Canvas vêm da paleta: todo preenchimento desenhado está na paleta atual
        from softphone.ui import theme

        self.pump(timeout=0.2)
        p = theme.palette()
        known = {v.lower() for v in vars(p).values() if isinstance(v, str)}
        known |= {getattr(p, a).lower() for a in ("disabled_bg", "zebra", "select_bg")}
        cv = self.app.dialpad.call_button
        for item in cv.find_all():
            fill = cv.itemcget(item, "fill")
            if fill.startswith("#"):
                self.assertIn(fill.lower(), known)


def theme_px(n):
    from softphone.ui import theme

    return theme.px(n)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAS_DISPLAY, "sem DISPLAY/Tk: smoke de UI ignorado")
class UiTraySmokeTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui.app import SoftphoneApp
        from softphone.ui.dev_fake import FakeSoftphoneService

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        self.api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.api.start()
        self.tray = FakeTray()
        self.app = SoftphoneApp(self.root, self.api, demo=True, tray=self.tray)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.app.quit_app()
        except tk.TclError:
            pass

    def pump(self, cond=None, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if cond is not None and cond():
                return True
            time.sleep(0.01)
        if cond is not None:
            self.fail("timeout esperando a UI")
        return True

    def test_tray_started_with_tooltip(self):
        self.assertTrue(self.tray.active)
        self.assertIn("Universal Simple SIP", self.tray.statuses[0][0])
        self.assertEqual(self.tray.on_quit, self.app.quit_app)
        self.assertEqual(self.tray.on_show, self.app.show_window)

    def test_request_close_hides_without_stopping_service(self):
        self.root.deiconify()
        self.root.update()
        self.app.request_close()
        self.root.update()
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertFalse(self.api._stopped)
        self.assertEqual(self.tray.stops, 0)
        self.assertEqual(len(self.tray.balloons), 1)  # aviso uma vez por sessão
        self.app.show_window()
        self.root.update()
        self.assertEqual(self.root.state(), "normal")
        self.app.request_close()
        self.assertEqual(len(self.tray.balloons), 1)

    def test_request_close_quits_when_option_off(self):
        s = self.api.get_app_settings()
        s.close_to_tray = False
        self.api.set_app_settings(s)
        self.app.request_close()
        self.assertTrue(self.api._stopped)
        self.assertEqual(self.tray.stops, 1)

    def test_request_close_quits_without_active_tray(self):
        self.tray.active = False
        self.app.request_close()
        self.assertTrue(self.api._stopped)

    def test_quit_app_stops_tray_and_service(self):
        self.app.quit_app()
        self.assertTrue(self.api._stopped)
        self.assertEqual(self.tray.stops, 1)
        wait_until(lambda: not app_threads(), 2)
        self.app.quit_app()  # idempotente
        self.assertEqual(self.tray.stops, 1)

    def test_incoming_call_with_hidden_window_shows_it(self):
        self.app.hide_to_tray()
        with mock.patch.object(self.app, "show_window", wraps=self.app.show_window) as show:
            self.api.simulate_incoming("3000", "Maria")
            self.pump(lambda: show.called)
        self.assertEqual(self.root.state(), "normal")
        self.assertTrue(any(t == "Chamada recebida" for t, _ in self.tray.balloons))

    def test_geometry_unchanged_while_hidden(self):
        self.root.deiconify()
        self.root.update()
        self.app.hide_to_tray()
        before = self.root.geometry()
        self.app._fit_height()
        self.app._update_minsize()
        self.assertEqual(self.root.geometry(), before)

    def test_tooltip_follows_registration_and_calls(self):
        self.pump()
        self.app._sync_tray()
        base = self.tray.statuses[-1][0]
        self.app.place_call("1002")
        self.pump(lambda: self.tray.statuses[-1][0] != base)
        self.assertIn("em chamada", self.tray.statuses[-1][0])
