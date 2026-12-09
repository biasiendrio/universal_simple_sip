"""UI: registro único pelos chips, barra de menu com logo, copiar número (histórico/contatos) e o fake service.

Só os testes de Tk exigem DISPLAY (a janela fica oculta). Nada de rede, áudio ou chaveiro: usa o ``FakeSoftphoneService``.
"""

from __future__ import annotations

import os
import queue
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import tkinter as tk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]

from softphone.core.events import AccountsChanged, RegistrationChanged
from softphone.domain.enums import RegState
from tests.helpers import wait_until

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None


def drain(api) -> list:
    out = []
    while True:
        try:
            out.append(api.events.get_nowait())
        except queue.Empty:
            return out


class FakeSingleRegistrationTest(unittest.TestCase):
    """O ``FakeSoftphoneService`` (--demo) espelha o registro único do serviço real."""

    def setUp(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        self.api = FakeSoftphoneService(speed=50.0, autoplay=False)
        self.addCleanup(self.api.stop)
        self.a, self.b = [a.id for a in self.api.list_accounts()]

    def states(self):
        return {s.account_id: s.state for s in self.api.get_account_statuses()}

    def test_default_is_true_and_start_registers_only_the_active_account(self):
        self.assertTrue(self.api.get_app_settings().single_registration)
        self.api.start()
        wait_until(lambda: self.states()[self.a] is RegState.REGISTERED)
        time.sleep(0.2)
        self.assertEqual(self.states()[self.b], RegState.UNREGISTERED)

    def test_register_b_unregisters_a_and_sets_default(self):
        self.api.start()
        wait_until(lambda: self.states()[self.a] is RegState.REGISTERED)
        self.api.register(self.b)
        wait_until(lambda: self.states() == {self.a: RegState.UNREGISTERED, self.b: RegState.REGISTERED})
        self.assertEqual(self.api.get_default_account_id(), self.b)
        self.assertEqual({s.account_id: s.is_default for s in self.api.get_account_statuses()}, {self.a: False, self.b: True})

    def test_register_none_registers_only_active(self):
        self.api.start()
        wait_until(lambda: self.states()[self.a] is RegState.REGISTERED)
        self.api.unregister()
        wait_until(lambda: set(self.states().values()) == {RegState.UNREGISTERED})
        self.api.register(None)
        wait_until(lambda: self.states()[self.a] is RegState.REGISTERED)
        time.sleep(0.2)
        self.assertEqual(self.states()[self.b], RegState.UNREGISTERED)

    def test_multi_mode_registers_all(self):
        s = self.api.get_app_settings()
        s.single_registration = False
        self.api.set_app_settings(s)
        self.api.start()
        wait_until(lambda: set(self.states().values()) == {RegState.REGISTERED})

    def test_active_call_survives_switch(self):
        self.api.start()
        wait_until(lambda: self.states()[self.a] is RegState.REGISTERED)
        self.api.call("1002", self.a)
        wait_until(lambda: any(c.state.name == "CONNECTED" for c in self.api.list_calls()))
        self.api.register(self.b)
        wait_until(lambda: self.states()[self.a] is RegState.UNREGISTERED)
        self.assertTrue(any(c.state.name == "CONNECTED" for c in self.api.list_calls()))

    def test_demo_script_still_runs_two_calls_with_waiting(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=30.0, autoplay=True)
        self.addCleanup(api.stop)
        api.start()
        wait_until(lambda: any(getattr(c, "state", None) and c.state.name == "INCOMING" for c in api.list_calls()), timeout=8,
                   msg="chamada em espera do roteiro")


@unittest.skipUnless(HAS_DISPLAY, "sem DISPLAY/Tk: teste de UI ignorado")
class UiBase(unittest.TestCase):
    autostart = True

    def setUp(self):
        from softphone.ui.app import SoftphoneApp
        from softphone.ui.dev_fake import FakeSoftphoneService

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        self.api = FakeSoftphoneService(speed=30.0, autoplay=False)
        self.api.start()
        self.app = SoftphoneApp(self.root, self.api, demo=True)
        self.addCleanup(self._close)
        self.a, self.b = [a.id for a in self.api.list_accounts()]
        self.pump(lambda: self.state(self.a) is RegState.REGISTERED)

    def _close(self):
        try:
            self.root.withdraw()
            self.app.close()
        except tk.TclError:
            pass

    def pump(self, cond=None, timeout=3.0):
        """Processa eventos até ``cond`` valer (falha no timeout); sem ``cond``, só ~0,2 s."""
        end = time.monotonic() + (timeout if cond is not None else 0.2)
        while time.monotonic() < end:
            self.root.update()
            if cond is not None and cond():
                return True
            time.sleep(0.01)
        if cond is not None:
            self.fail("timeout esperando a UI")
        return True

    def show(self):
        """Mapeia a janela (geometria real e eventos de teclado só existem com a janela visível)."""
        self.root.deiconify()
        self.root.update()
        self.root.focus_force()
        self.pump()

    def state(self, account_id):
        return self.app.accounts_vm.get(account_id).state

    def chip(self, account_id):
        return self.app.status_bar._chips[account_id]


class ChipClickTest(UiBase):
    def test_initial_state_only_active_account_registered(self):
        self.pump()
        self.assertEqual(self.state(self.b), RegState.UNREGISTERED)
        self.assertIn("Registrada", self.chip(self.a)._label.cget("text"))
        self.assertIn("Não registrada", self.chip(self.b)._label.cget("text"))  # texto, não só cor

    def test_click_on_unregistered_chip_switches_accounts(self):
        self.chip(self.b)._clicked(None)
        self.pump(lambda: self.state(self.b) is RegState.REGISTERED and self.state(self.a) is RegState.UNREGISTERED)
        self.assertIn("Registrada", self.chip(self.b)._label.cget("text"))
        self.assertIn("Não registrada", self.chip(self.a)._label.cget("text"))
        self.assertEqual(self.api.get_default_account_id(), self.b)
        self.chip(self.a)._clicked(None)  # e de volta
        self.pump(lambda: self.state(self.a) is RegState.REGISTERED and self.state(self.b) is RegState.UNREGISTERED)

    def test_click_on_registered_chip_is_noop(self):
        with mock.patch.object(self.api, "register", wraps=self.api.register) as reg:
            self.chip(self.a)._clicked(None)
            self.pump()
            reg.assert_not_called()
        self.assertEqual(self.state(self.a), RegState.REGISTERED)

    def test_click_while_registering_is_noop(self):
        self.app.accounts_vm.apply(RegistrationChanged(self.b, RegState.REGISTERING))
        self.app._refresh_account_views()
        with mock.patch.object(self.api, "register") as reg:
            self.chip(self.b)._clicked(None)
            reg.assert_not_called()

    def test_keyboard_return_and_space_do_the_same(self):
        self.show()
        for key in ("<Return>", "<space>"):
            target, other = (self.b, self.a) if self.state(self.b) is not RegState.REGISTERED else (self.a, self.b)
            chip = self.chip(target)
            self.assertTrue(chip.bind(key), key)
            chip.focus_force()
            self.root.update()
            chip.event_generate(key)
            self.pump(lambda: self.state(target) is RegState.REGISTERED and self.state(other) is RegState.UNREGISTERED)

    def test_chip_is_focusable_and_has_no_popup_menu(self):
        chip = self.chip(self.b)
        self.assertTrue(str(chip.cget("takefocus")) in ("1", "True", "true"))
        self.assertFalse(hasattr(self.app.status_bar, "_menu"))
        self.assertFalse(hasattr(self.app, "edit_account"))
        with mock.patch("tkinter.Menu.tk_popup") as popup:
            chip._clicked(None)
            popup.assert_not_called()

    def test_status_bar_takes_only_on_register(self):
        from softphone.ui.status_bar import StatusBar

        with self.assertRaises(TypeError):
            StatusBar(self.root, on_register=lambda _i: None, on_unregister=lambda _i: None, on_edit=lambda _i: None)

    def test_status_bar_without_rows_hints_at_accounts_menu(self):
        self.api.set_default_account(None)
        for acc in list(self.api.list_accounts()):
            self.api.remove_account(acc.id)
        self.pump(lambda: not self.app.status_bar._chips)
        self.assertIn("Contas", self.app.status_bar._message.cget("text"))


class MenuBarTest(UiBase):
    def labels(self, menu):
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) == "command"]

    def test_custom_menu_bar_replaces_native_one(self):
        self.assertEqual(str(self.root.cget("menu")), "")
        bar = self.app.menubar
        self.assertEqual([b.cget("text") for b in bar.buttons], ["Arquivo", "Contas", "Ferramentas"])
        self.assertEqual(bar.winfo_manager(), "pack")

    def test_menus_keep_all_items(self):
        file_menu, accounts_menu, tools_menu = self.app.menubar.menus
        self.assertEqual(self.labels(file_menu), ["Sair"])
        self.assertEqual(file_menu.entrycget(0, "accelerator"), "Ctrl+Q")
        accounts_menu.configure()  # garante o postcommand já ligado
        self.app._refresh_accounts_menu(accounts_menu)
        self.assertEqual(self.labels(accounts_menu), ["Gerenciar contas...", "Registrar conta ativa", "Cancelar registro"])
        self.assertEqual(self.labels(tools_menu), ["Configurações...", "Log SIP"])
        self.assertEqual(tools_menu.entrycget(0, "accelerator"), "Ctrl+,")

    def test_accounts_menu_labels_follow_the_mode(self):
        accounts_menu = self.app.menubar.menus[1]
        s = self.api.get_app_settings()
        s.single_registration = False
        self.api.set_app_settings(s)
        self.app._refresh_accounts_menu(accounts_menu)
        self.assertEqual(self.labels(accounts_menu)[1:], ["Registrar todas as contas", "Cancelar registro de todas"])

    def test_accounts_menu_register_and_unregister_actions(self):
        accounts_menu = self.app.menubar.menus[1]
        self.api.unregister()
        self.pump(lambda: self.state(self.a) is RegState.UNREGISTERED)
        accounts_menu.invoke(accounts_menu.index("Registrar conta ativa"))
        self.pump(lambda: self.state(self.a) is RegState.REGISTERED)
        self.assertEqual(self.state(self.b), RegState.UNREGISTERED)
        accounts_menu.invoke(accounts_menu.index("Cancelar registro"))
        self.pump(lambda: self.state(self.a) is RegState.UNREGISTERED)

    def test_manage_accounts_item_opens_the_dialog(self):
        accounts_menu = self.app.menubar.menus[1]
        accounts_menu.invoke(0)
        self.pump()
        self.assertTrue(self.app._accounts_dialog.winfo_exists())
        self.app._accounts_dialog.destroy()

    def test_logo_on_the_right_is_decorative_and_keeps_reference(self):
        bar = self.app.menubar
        self.show()
        self.assertIsNotNone(bar.logo)
        self.assertIsNotNone(bar._logo_image)  # sem a referência o Tk descartaria a imagem
        self.assertEqual(bar.logo.pack_info()["side"], "right")
        self.assertGreater(bar.logo.winfo_x(), bar.buttons[-1].winfo_x() + bar.buttons[-1].winfo_width())
        self.assertGreater(bar.logo.winfo_x() + bar.logo.winfo_width(), bar.winfo_width() - 30)  # canto direito
        self.assertTrue(24 <= int(bar._logo_image.height()) <= 64)
        self.assertEqual(bar.logo.bind("<Button-1>"), "")  # sem clique

    def test_missing_logo_fails_silently(self):
        from softphone.ui import menubar, theme

        with tempfile.TemporaryDirectory() as empty, mock.patch.object(theme, "ASSETS_DIR", Path(empty)):
            self.assertIsNone(menubar.load_logo(self.root))
            bar = menubar.MenuBar(self.root)
            self.assertIsNone(bar.set_logo())
            bar.add_menu("Teste", 0)
            bar.destroy()

    def test_keyboard_shortcuts_open_menus(self):
        bar = self.app.menubar
        self.assertTrue(self.root.bind("<F10>"))
        for key in ("<Alt-a>", "<Alt-c>", "<Alt-f>"):
            self.assertTrue(self.root.bind(key), key)
        with mock.patch("tkinter.Menu.tk_popup") as popup:
            bar.post(0)
            bar.post(bar.buttons[2])
            self.assertEqual(popup.call_count, 2)

    def test_pick_logo_size(self):
        from softphone.ui.menubar import pick_logo_size

        self.assertEqual(pick_logo_size(28), 32)
        self.assertEqual(pick_logo_size(32), 32)
        self.assertEqual(pick_logo_size(40), 48)
        self.assertEqual(pick_logo_size(1000), 128)


class CopyNumberTest(UiBase):
    def setUp(self):
        super().setUp()
        self.hv = self.app.history_view
        self.pump()

    def status_text(self):
        return self.app.status_bar._message.cget("text")

    def first_row(self):
        iid = self.hv.tree.get_children()[0]
        return iid, self.hv._entries[iid]

    def test_button_disabled_without_selection_and_enabled_with(self):
        self.assertEqual(str(self.hv.copy_button.cget("state")), "disabled")
        iid, _ = self.first_row()
        self.hv.tree.selection_set(iid)
        self.pump()
        self.assertEqual(str(self.hv.copy_button.cget("state")), "normal")
        self.hv.tree.selection_remove(iid)
        self.pump()
        self.assertEqual(str(self.hv.copy_button.cget("state")), "disabled")

    def test_copy_button_puts_raw_number_on_clipboard_and_reports(self):
        iid, entry = self.first_row()
        self.hv.tree.selection_set(iid)
        self.pump()  # <<TreeviewSelect>> habilita o botão
        self.root.clipboard_clear()
        self.hv.copy_button.invoke()
        self.assertEqual(self.root.clipboard_get(), entry.remote_number)
        self.assertEqual(self.status_text(), "Número copiado")

    def test_ctrl_c_on_the_list_copies(self):
        iid, entry = self.first_row()
        self.hv.tree.selection_set(iid)
        self.assertTrue(self.hv.tree.bind("<Control-c>"))
        self.root.clipboard_clear()
        self.root.clipboard_append("antes")
        self.assertEqual(self.hv._copy_key(None), "break")
        self.assertEqual(self.root.clipboard_get(), entry.remote_number)

    def test_without_selection_nothing_is_copied(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("intacto")
        self.hv._copy_number()
        self.assertEqual(self.root.clipboard_get(), "intacto")
        self.assertEqual(self.status_text(), "")

    def test_context_menu_has_call_copy_add_contact_delete(self):
        m = self.hv._menu
        labels = [m.entrycget(i, "label") for i in range(m.index("end") + 1) if m.type(i) == "command"]
        self.assertEqual(labels, ["Ligar", "Copiar número", "Adicionar contato...", "Apagar"])
        iid, entry = self.first_row()
        self.hv.tree.selection_set(iid)
        self.root.clipboard_clear()
        m.invoke(m.index("Copiar número"))
        self.assertEqual(self.root.clipboard_get(), entry.remote_number)

    def test_contacts_view_copies_the_number_too(self):
        cv = self.app.contacts_view
        self.pump()
        self.assertEqual(str(cv.copy_button.cget("state")), "disabled")
        iid = cv.tree.get_children()[0]
        cv.tree.selection_set(iid)
        self.pump()
        self.assertEqual(str(cv.copy_button.cget("state")), "normal")
        number = cv.tree.set(iid, "number")
        self.root.clipboard_clear()
        cv.copy_button.invoke()
        self.assertEqual(self.root.clipboard_get(), number)
        self.assertEqual(self.status_text(), "Número copiado")
        self.root.clipboard_clear()
        self.assertEqual(cv._copy_key(None), "break")
        self.assertEqual(self.root.clipboard_get(), number)


class SettingsCheckboxTest(UiBase):
    def test_checkbox_defaults_to_checked_and_saves(self):
        from softphone.ui.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.root, self.api)
        self.assertTrue(dlg.single_registration.get())
        texts = []

        def walk(w):
            for c in w.winfo_children():
                try:
                    texts.append(c.cget("text"))
                except tk.TclError:
                    pass
                walk(c)

        walk(dlg)
        self.assertIn("Registrar apenas uma conta por vez", texts)
        self.pump(lambda: dlg._devices is not None)
        dlg.single_registration.set(False)
        dlg._save()
        self.assertFalse(self.api.get_app_settings().single_registration)
        dlg2 = SettingsDialog(self.root, self.api)
        self.assertFalse(dlg2.single_registration.get())
        self.pump(lambda: dlg2._devices is not None)
        self.pump()  # deixa o _check_devices pendente rodar antes de destruir o diálogo
        dlg2.destroy()


if __name__ == "__main__":
    unittest.main()
