"""Fontes embutidas: config (ui_font/digit_font) e integridade dos arquivos em ui/assets/fonts. Sem Tk."""

from __future__ import annotations

import dataclasses
import json
import unittest
from pathlib import Path

from softphone.config.models import FONT_FAMILIES, VALID_FONTS, AppSettings, validate_app_settings
from softphone.config.store import ConfigStore, settings_from_dict, settings_to_dict
from tests.helpers import ServiceCase, TmpHomeCase, wait_until

FONTS_DIR = Path(__file__).resolve().parent.parent / "softphone" / "ui" / "assets" / "fonts"


class FontSettingsTest(unittest.TestCase):
    def test_defaults(self):
        s = AppSettings()
        self.assertEqual((s.ui_font, s.digit_font), ("inter", "jetbrains_mono"))

    def test_valid_fonts_and_families(self):
        self.assertEqual(set(VALID_FONTS), {"system", "inter", "jetbrains_mono", "ubuntu_mono"})
        self.assertEqual(FONT_FAMILIES, {"inter": "Inter", "jetbrains_mono": "JetBrains Mono", "ubuntu_mono": "Ubuntu Mono"})
        self.assertNotIn("system", FONT_FAMILIES)

    def test_old_config_without_keys_gets_defaults(self):
        old = {"version": 2, "accounts": [], "theme": "dark"}
        s = settings_from_dict(old)
        self.assertEqual((s.ui_font, s.digit_font), ("inter", "jetbrains_mono"))
        self.assertEqual(s.theme, "dark")

    def test_invalid_values_become_default(self):
        for bad in ("comic_sans", "", "INTER", None, 5, ["inter"], {"a": 1}):
            with self.subTest(bad=bad):
                s = settings_from_dict({"version": 2, "ui_font": bad, "digit_font": bad})
                self.assertEqual((s.ui_font, s.digit_font), ("inter", "jetbrains_mono"))

    def test_one_invalid_keeps_the_other(self):
        s = settings_from_dict({"version": 2, "ui_font": "ubuntu_mono", "digit_font": "xx"})
        self.assertEqual((s.ui_font, s.digit_font), ("ubuntu_mono", "jetbrains_mono"))

    def test_roundtrip_every_value(self):
        for ui in VALID_FONTS:
            for dg in VALID_FONTS:
                with self.subTest(ui=ui, dg=dg):
                    s = AppSettings(ui_font=ui, digit_font=dg)
                    d = json.loads(json.dumps(settings_to_dict(s)))
                    self.assertEqual((d["ui_font"], d["digit_font"]), (ui, dg))
                    r = settings_from_dict(d)
                    self.assertEqual((r.ui_font, r.digit_font), (ui, dg))

    def test_validate_accepts_all_valid(self):
        for v in VALID_FONTS:
            self.assertEqual(validate_app_settings(AppSettings(ui_font=v, digit_font=v)), [])

    def test_validate_rejects_invalid_ui_font(self):
        errors = validate_app_settings(dataclasses.replace(AppSettings(), ui_font="comic_sans"))
        self.assertEqual(len(errors), 1)
        self.assertIn("interface", errors[0])

    def test_validate_rejects_invalid_digit_font(self):
        errors = validate_app_settings(dataclasses.replace(AppSettings(), digit_font="x"))
        self.assertEqual(len(errors), 1)
        self.assertIn("número", errors[0])

    def test_validate_reports_both(self):
        self.assertEqual(len(validate_app_settings(AppSettings(ui_font="a", digit_font="b"))), 2)


class FontSettingsStoreTest(TmpHomeCase):
    def test_save_and_load_persist_fonts(self):
        store = ConfigStore(self.home)
        store.save(AppSettings(ui_font="system", digit_font="ubuntu_mono"))
        r = ConfigStore(self.home).load()
        self.assertEqual((r.ui_font, r.digit_font), ("system", "ubuntu_mono"))

    def test_old_file_on_disk_opens_with_defaults(self):
        store = ConfigStore(self.home)
        store.save(AppSettings())
        path = next(self.home.glob("config.json"))
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("ui_font")
        data.pop("digit_font")
        path.write_text(json.dumps(data), encoding="utf-8")
        r = ConfigStore(self.home).load()
        self.assertEqual((r.ui_font, r.digit_font), ("inter", "jetbrains_mono"))


class FontSettingsServiceTest(ServiceCase):
    def test_set_app_settings_copies_and_persists_fonts(self):
        svc = self.build()
        svc.start()
        s = svc.get_app_settings()
        self.assertEqual((s.ui_font, s.digit_font), ("inter", "jetbrains_mono"))
        svc.set_app_settings(dataclasses.replace(s, ui_font="system", digit_font="ubuntu_mono"))
        g = svc.get_app_settings()
        self.assertEqual((g.ui_font, g.digit_font), ("system", "ubuntu_mono"))

        def saved():
            path = self.home / "config.json"
            if not path.exists():
                return False
            d = json.loads(path.read_text(encoding="utf-8"))
            return (d.get("ui_font"), d.get("digit_font")) == ("system", "ubuntu_mono")

        wait_until(saved, msg="config.json sem as fontes novas")
        r = ConfigStore(self.home).load()
        self.assertEqual((r.ui_font, r.digit_font), ("system", "ubuntu_mono"))


class BundledFontFilesTest(unittest.TestCase):
    TTFS = ("Inter-Regular.ttf", "Inter-Bold.ttf", "JetBrainsMono-Regular.ttf", "JetBrainsMono-Bold.ttf")
    LICENSES = ("OFL-Inter.txt", "OFL-JetBrainsMono.txt")

    def test_ttfs_exist_and_have_truetype_signature(self):
        for name in self.TTFS:
            with self.subTest(name=name):
                p = FONTS_DIR / name
                self.assertTrue(p.is_file(), f"falta {p}")
                self.assertGreater(p.stat().st_size, 50_000)
                self.assertIn(p.read_bytes()[:4], (b"\x00\x01\x00\x00", b"true", b"OTTO"))

    def test_ttfs_are_truetype_not_cff(self):
        for name in self.TTFS:
            self.assertEqual((FONTS_DIR / name).read_bytes()[:4], b"\x00\x01\x00\x00", name)

    def test_ofl_licenses_exist(self):
        for name in self.LICENSES:
            with self.subTest(name=name):
                p = FONTS_DIR / name
                self.assertTrue(p.is_file(), f"falta {p}")
                text = p.read_text(encoding="utf-8", errors="replace")
                self.assertIn("SIL OPEN FONT LICENSE", text.upper())

    def test_ubuntu_mono_still_present_with_license(self):
        for name in ("UbuntuMono-R.ttf", "UbuntuMono-B.ttf", "UFL.txt"):
            self.assertTrue((FONTS_DIR / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
