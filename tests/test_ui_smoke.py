"""Smoke da UI Tk com o serviço de demonstração (spec v2, §11.3). Só roda com DISPLAY; a janela fica oculta.

Nenhuma rede, nenhum áudio, nenhum chaveiro: ``FakeSoftphoneService`` é todo em memória/tempfile. Cada teste fecha
a aplicação por ``app.close()`` (que destrói a janela) e agenda tudo por ``after``/``update`` sem ``mainloop``.
"""

from __future__ import annotations

import os
import time
import unittest

try:
    import tkinter as tk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]

from softphone.domain.enums import CallState
from tests.helpers import app_threads, wait_until

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None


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
        self.pump(timeout=0.2)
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
        self.assertEqual(sent, [(self.app.calls_vm.active.call_id, "7")])
        self.assertEqual(d.number.get(), "")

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
