"""Tema visual único do softphone (Tkinter/ttk): paleta, detecção claro/escuro e estilos.

* ``detect_scheme()`` descobre se o sistema está em modo claro ou escuro (sem dependências extras):
  ``SOFTPHONE_THEME`` (``light``/``dark``, para forçar) > ``GTK_THEME`` > ``gsettings color-scheme``
  > nome do ``gtk-theme`` > ``~/.config/gtk-3.0/settings.ini`` > ``kdeglobals`` > claro.
* ``apply(root)`` usa ``clam`` como base, cria fontes nomeadas a partir da fonte do sistema e registra
  todos os estilos (``Success.TButton``, ``Danger.TButton``, cartões de chamada, etc.).
  Os botões do app são ``RoundButton`` (``widgets.py``) e pegam cores de ``button_colors``; os estilos ``*.TButton`` ficam como legado.
  É idempotente: pode ser chamada várias vezes no mesmo ``Tk`` (as fontes nomeadas são reconfiguradas no lugar).
* ``reapply(root, scheme, ui_font, digit_font)`` troca tema e fontes ao vivo: reaplica os estilos, repinta os
  widgets ``tk`` nativos (menus, texto, listas, popdown do combobox, toplevels) e dispara ``<<ThemeChanged>>``
  em todos os widgets; quem guarda cor/fonte própria deve tratar esse evento.
* ``px(n)`` escala medidas em pixels pelo DPI efetivo do Tk (sem alterar ``tk scaling``: fontes em pontos
  já acompanham o DPI do sistema).
* Todos os demais módulos de ``ui/`` pegam cores/fontes daqui; nenhum define cor própria.
"""

from __future__ import annotations

import configparser
import logging
import os
import re
import subprocess
import sys
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Mapping

from softphone.config.models import FONT_FAMILIES

log = logging.getLogger(__name__)

LIGHT = "light"
DARK = "dark"

# Variantes visuais dos cartões de chamada (calls_panel).
CARD_VARIANTS = ("Row", "Active", "Wait", "Held")

# Nomes das fontes nomeadas (use ``font("bold")`` etc.).
_FONT_NAMES = {
    "base": "SfBase", "bold": "SfBold", "small": "SfSmall", "small_bold": "SfSmallBold",
    "title": "SfTitle", "big": "SfBig", "key": "SfKey", "dial": "SfDial", "mono": "SfMono",
}


# ---------------------------------------------------------------- cores
def _rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _hex(rgb: tuple[float, float, float]) -> str:
    r, g, b = (max(0, min(255, round(v))) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def mix(a: str, b: str, t: float) -> str:
    """Mistura ``a`` (t=0) com ``b`` (t=1)."""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(x * (1 - t) + y * t for x, y in zip(ra, rb)))  # type: ignore[arg-type]


def shade(color: str, t: float) -> str:
    """Clareia (tema escuro) ou escurece (tema claro) ``color`` em ``t`` (0 a 1): hover e pressed."""
    return mix(color, "#ffffff" if _current.p.dark else "#000000", t)


def _luminance(color: str) -> float:
    def chan(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (chan(v) for v in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def on_color(bg: str) -> str:
    """Texto legível (quase branco ou quase preto) sobre ``bg``."""
    return "#ffffff" if contrast(bg, "#ffffff") >= contrast(bg, "#1b1b1b") else "#1b1b1b"


@dataclass(frozen=True)
class Palette:
    """Cores de um tema. Valores de ``informacoes/Universal Simple SIP - especificacoes de layout.txt``."""

    bg: str  # fundo da janela
    surface: str  # teclas, cartões, listas, seletores
    surface_alt: str  # barra de menu, rodapé, cabeçalhos
    button: str  # botão neutro
    border: str
    fg: str
    muted: str
    accent: str  # PREENCHIMENTO (botão Ligar, logo); o texto por cima é ``on_accent``
    on_accent: str
    accent_line: str  # foco, seleção de texto e ícones sobre ``bg``/``surface`` (>= 4,5:1)
    accent_line_soft: str  # bordas e ícones (>= 3:1)
    accent_text: str  # texto da aba ativa
    info: str  # azul: só "Em espera"
    success: str
    danger: str
    warning: str
    danger_text: str  # vermelho legível sobre ``bg`` (erros, perdidas)
    field_bg: str  # campo do número
    tab_track: str  # trilho das abas em pílula
    tab_active: str  # aba ativa
    key_bg: str
    key_hover: str
    key_pressed: str
    key_border: str
    divider: str
    digit_fg: str  # dígitos e número digitado
    # pontos de registro: cinza, amarelo, verde, vermelho
    dot_gray: str
    dot_yellow: str
    dot_green: str
    dot_red: str
    dark: bool = False

    @property
    def disabled_bg(self) -> str:
        return mix(self.bg, self.fg, 0.07)

    @property
    def zebra(self) -> str:
        return mix(self.surface, self.fg, 0.045)

    @property
    def select_bg(self) -> str:
        return mix(self.surface, self.accent, 0.30 if self.dark else 0.22)


LIGHT_PALETTE = Palette(
    bg="#f6f9f4", surface="#ffffff", surface_alt="#eef3ea", button="#e6ede2", border="#d3decd",
    fg="#13201a", muted="#5a6e55", accent="#8ae234", on_accent="#0b140d",
    accent_line="#337a0c", accent_line_soft="#3f8f12", accent_text="#337a0c", info="#1c71d8",
    success="#1d7f45", danger="#c01c28", warning="#f2b01e", danger_text="#c01c28",
    field_bg="#ffffff", tab_track="#eaf0e6", tab_active="#ffffff", key_bg="#ffffff",
    key_hover="#f0f5ec", key_pressed="#e3eddc", key_border="#e1e9dc", divider="#e3eadf", digit_fg="#0b140d",
    dot_gray="#8a9b86", dot_yellow="#e5a50a", dot_green="#4e9f12", dot_red="#e01b24", dark=False,
)
DARK_PALETTE = Palette(
    bg="#0f1512", surface="#161f19", surface_alt="#0b100d", button="#1e2b22", border="#243328",
    fg="#e8f2e4", muted="#8fa68a", accent="#8ae234", on_accent="#0b140d",
    accent_line="#8ae234", accent_line_soft="#8ae234", accent_text="#b8f26e", info="#78aeed",
    success="#208649", danger="#c4343f", warning="#e5a50a", danger_text="#ff8a80",
    field_bg="#0b100d", tab_track="#131b16", tab_active="#22301f", key_bg="#161f19",
    key_hover="#1e2b22", key_pressed="#26382b", key_border="#1f2c23", divider="#1c2820", digit_fg="#f2faee",
    dot_gray="#6b7f67", dot_yellow="#f5c211", dot_green="#8ae234", dot_red="#ff7b63", dark=True,
)


def palette_for(scheme: str) -> Palette:
    return DARK_PALETTE if scheme == DARK else LIGHT_PALETTE


# ---------------------------------------------------------------- botões (RoundButton e estilos ttk legados)
BUTTON_VARIANTS = ("neutral", "accent", "success", "danger", "warning", "danger_soft", "menu", "chip", "icon")
BUTTON_SIZES = ("md", "compact", "menu")
# Nome de estilo ttk (como era usado em ``ttk.Button``) -> variante.
STYLE_VARIANTS = {
    "TButton": "neutral", "Accent.TButton": "accent", "Success.TButton": "success", "Danger.TButton": "danger",
    "Warning.TButton": "warning", "DangerSoft.TButton": "danger_soft", "MenuBar.TMenubutton": "menu",
    "Chip.TButton": "chip", "Icon.TButton": "icon",
}
_FILLED_VARIANTS = ("accent", "success", "danger", "warning")


@dataclass(frozen=True)
class ButtonColors:
    """Cores de uma variante de botão. ``disabled_*`` não precisam de contraste mínimo (o texto permanece e o Tab pula)."""

    bg: str
    fg: str
    hover: str
    pressed: str
    border: str | None
    ring: str  # anel de foco (>= 3:1 sobre bg, surface e os tons dos cartões)
    disabled_bg: str
    disabled_fg: str


@dataclass(frozen=True)
class ButtonMetrics:
    """Medidas em pixels de tela (já escaladas por ``px``). O canvas inclui ``margin`` por lado para o anel de foco."""

    height: int
    radius: int
    pad_x: int
    min_width: int
    margin: int
    ring: int


def button_colors(variant: str, scheme: str | Palette | None = None) -> ButtonColors:
    """Cores do botão ``variant`` no tema atual (ou em ``scheme``: ``light``/``dark`` ou uma ``Palette``)."""
    p = scheme if isinstance(scheme, Palette) else (palette_for(scheme) if scheme else palette())
    common = dict(ring=p.accent_line, disabled_bg=p.disabled_bg, disabled_fg=p.muted)
    if variant in _FILLED_VARIANTS:
        color = {"accent": p.accent, "success": p.success, "danger": p.danger, "warning": p.warning}[variant]
        fg = p.on_accent if variant == "accent" else on_color(color)
        # hover/pressed escurecem nos dois temas: o texto claro ou escuro mantém o contraste
        return ButtonColors(color, fg, mix(color, "#000000", 0.10), mix(color, "#000000", 0.20), None, **common)
    if variant == "danger_soft":
        return ButtonColors(p.button, p.danger_text, mix(p.button, p.danger, 0.04), mix(p.button, p.danger, 0.07), p.border, **common)
    if variant == "menu":
        return ButtonColors(p.surface_alt, p.fg, mix(p.surface_alt, p.fg, 0.12), mix(p.surface_alt, p.fg, 0.20), None, **common)
    if variant == "chip":
        return ButtonColors(p.surface, p.fg, mix(p.surface, p.fg, 0.08), mix(p.surface, p.fg, 0.16), p.border, **common)
    if variant == "icon":
        return ButtonColors(p.bg, p.fg, p.key_hover, p.key_pressed, None, **common)
    return ButtonColors(p.button, p.fg, mix(p.button, p.fg, 0.08), mix(p.button, p.fg, 0.16), p.border, **common)


def button_font_kind(variant: str) -> str:
    """Fonte do rótulo: negrito nos botões de ação preenchidos."""
    return "bold" if variant in _FILLED_VARIANTS else "base"


def button_metrics(size: str = "md") -> ButtonMetrics:
    """``md`` 44 px (barras principais e diálogos), ``compact`` 36 px (painel de chamadas, log), ``menu`` 30 px (barra de menu)."""
    if size == "compact":
        return ButtonMetrics(px(36), px(10), px(14), px(64), px(3), px(2))
    if size == "menu":
        return ButtonMetrics(px(30), px(8), px(10), px(0), px(1), px(2))
    return ButtonMetrics(px(44), px(12), px(18), px(72), px(3), px(2))


# ---------------------------------------------------------------- detecção do sistema
_GS_CACHE: dict[tuple[str, str], str | None] = {}


def _gsettings(key: str, schema: str = "org.gnome.desktop.interface") -> str | None:
    """Consulta ``gsettings`` (cada chave só 1x até ``_GS_CACHE.clear()``, que o ``reapply`` faz ao salvar)."""
    ck = (schema, key)
    if ck not in _GS_CACHE:
        _GS_CACHE[ck] = _gsettings_run(key, schema)
    return _GS_CACHE[ck]


def _gsettings_run(key: str, schema: str) -> str | None:
    try:
        out = subprocess.run(
            ["gsettings", "get", schema, key], capture_output=True, text=True, timeout=1.5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip().strip("'\"") or None


def _gtk_ini_dark(home: Path) -> str | None:
    cp = configparser.ConfigParser(interpolation=None)
    for ver in ("gtk-4.0", "gtk-3.0"):
        try:
            if not cp.read(home / ".config" / ver / "settings.ini", encoding="utf-8"):
                continue
            sec = cp["Settings"]
        except (configparser.Error, OSError, KeyError, UnicodeDecodeError):
            continue
        if sec.get("gtk-application-prefer-dark-theme", "").strip().lower() in ("1", "true"):
            return DARK
        name = sec.get("gtk-theme-name", "")
        if "dark" in name.lower():
            return DARK
        if name:
            return LIGHT
    return None


def _kde_scheme(home: Path) -> str | None:
    try:
        text = (home / ".config" / "kdeglobals").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    m = re.search(r"^ColorScheme\s*=\s*(\S+)", text, re.MULTILINE)
    if not m:
        return None
    return DARK if "dark" in m.group(1).lower() else LIGHT


def detect_scheme(
    environ: Mapping[str, str] | None = None,
    gsettings: Callable[[str], str | None] | None = None,
    home: Path | None = None,
) -> str:
    """``"dark"`` ou ``"light"`` (padrão). Nunca levanta; ``gsettings`` e ``home`` são injetáveis."""
    env = os.environ if environ is None else environ
    gs = gsettings or _gsettings
    home = home or Path.home()
    if sys.platform == "win32" and environ is None and gsettings is None:
        return _windows_scheme()
    try:
        forced = env.get("SOFTPHONE_THEME", "").strip().lower()
        if forced in (LIGHT, DARK):
            return forced
        if sys.platform == "darwin" and environ is None and gsettings is None:
            return _macos_scheme()
        gtk_theme = env.get("GTK_THEME", "").strip().lower()
        if gtk_theme:
            return DARK if ("dark" in gtk_theme) else LIGHT
        color_scheme = gs("color-scheme")
        if color_scheme == "prefer-dark":
            return DARK
        if color_scheme == "prefer-light":
            return LIGHT
        name = gs("gtk-theme")
        if name:
            return DARK if "dark" in name.lower() else LIGHT
        return _gtk_ini_dark(home) or _kde_scheme(home) or LIGHT
    except Exception:  # detecção é só conveniência
        log.debug("Falha ao detectar o tema do sistema", exc_info=True)
        return LIGHT


_STYLE_WORDS = {"regular", "bold", "italic", "oblique", "light", "semi-light", "semilight", "medium", "semi-bold", "semibold", "book", "thin"}
# ``SOFTPHONE_FONT`` força a família da interface. Senão vale a escolha das Configurações (``ui_font``: Inter, JetBrains
# Mono e Ubuntu Mono vêm embutidas); em "Sistema": fonte do sistema (GNOME) ou a primeira disponível desta lista.
PREFERRED_FAMILY = ""
_FALLBACK_FAMILIES = (
    "Segoe UI", "SF Pro Text", "Helvetica Neue", "Ubuntu", "Cantarell", "Noto Sans", "DejaVu Sans",
    "Liberation Sans", "Open Sans", "Arial",
)
# Número digitado e dígitos do teclado.
_DIGIT_FAMILIES = (
    "Consolas", "Menlo", "DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono",
)


def _macos_scheme(run: Callable[..., "subprocess.CompletedProcess[str]"] | None = None) -> str:
    """Tema do macOS: ``defaults read -g AppleInterfaceStyle`` imprime ``Dark`` no modo escuro; no claro o comando falha."""
    try:
        out = (run or subprocess.run)(
            ["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True, timeout=1.5, check=False
        )
        return DARK if out.returncode == 0 and "dark" in out.stdout.lower() else LIGHT
    except (OSError, subprocess.SubprocessError):
        return LIGHT


def _windows_scheme() -> str:
    """Tema do Windows 10/11 (``AppsUseLightTheme`` = 0 é escuro). Nunca levanta."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return LIGHT if value else DARK
    except Exception:
        return LIGHT


def _load_fonts_macos() -> None:
    """macOS: registra as fontes embutidas só para este processo (CoreText, escopo de processo)."""
    import ctypes
    import ctypes.util

    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    ct = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreText"))
    cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
    cf.CFURLCreateFromFileSystemRepresentation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
    ct.CTFontManagerRegisterFontsForURL.restype = ctypes.c_bool
    ct.CTFontManagerRegisterFontsForURL.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    kscope_process = 1
    for f in sorted((ASSETS_DIR / "fonts").glob("*.ttf")):
        raw = str(f).encode()
        url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)
        if url:
            ct.CTFontManagerRegisterFontsForURL(url, kscope_process, None)


def _load_fonts_linux() -> None:
    """Linux: registra as fontes embutidas só para este processo (``FcConfigAppFontAddFile``; nada é instalado)."""
    import ctypes
    import ctypes.util

    name = ctypes.util.find_library("fontconfig")
    if not name:
        return
    lib = ctypes.CDLL(name)
    lib.FcConfigAppFontAddFile.restype = ctypes.c_int
    lib.FcConfigAppFontAddFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    for f in sorted((ASSETS_DIR / "fonts").glob("*.ttf")):
        lib.FcConfigAppFontAddFile(None, os.fsencode(str(f)))


_BUNDLED_LOADED = False  # as fontes embutidas são registradas 1x por processo (``_setup_fonts``)


def load_bundled_fonts() -> None:
    """Registra, só para este processo, as fontes embutidas (ui/assets/fonts): Inter, JetBrains Mono e Ubuntu Mono."""
    if sys.platform == "darwin":
        try:
            _load_fonts_macos()
        except Exception:
            log.debug("Falha ao carregar fontes embutidas (macOS)", exc_info=True)
        return
    if sys.platform.startswith("linux"):
        try:
            _load_fonts_linux()
        except Exception:  # sem fontconfig/ctypes: cai no fallback
            log.debug("Falha ao carregar fontes embutidas (Linux)", exc_info=True)
        return
    if sys.platform != "win32":
        return
    try:
        import ctypes

        FR_PRIVATE = 0x10
        for f in sorted((ASSETS_DIR / "fonts").glob("*.ttf")):
            ctypes.windll.gdi32.AddFontResourceExW(str(f), FR_PRIVATE, 0)
    except Exception:
        log.debug("Falha ao carregar fontes embutidas", exc_info=True)


def _parse_font(spec: str, families: set[str]) -> tuple[str | None, float | None]:
    """``'Fira Sans Semi-Light 10'`` -> (``'Fira Sans'``, 10.0), validando a família no Tk."""
    parts = spec.split()
    size: float | None = None
    if parts and re.fullmatch(r"\d+(\.\d+)?", parts[-1]):
        size = float(parts.pop())
    while parts and parts[-1].lower() in _STYLE_WORDS:
        if " ".join(parts) in families:
            break
        parts.pop()
    family = " ".join(parts)
    return (family if family in families else None), size


# ---------------------------------------------------------------- estado do tema
class Theme:
    def __init__(self, scheme: str = LIGHT) -> None:
        self.scheme = scheme
        self.p = palette_for(scheme)
        self.scale = 1.0
        self.fonts_ready = False
        self.ui_font = "system"
        self.digit_font = "system"

    @property
    def key(self) -> tuple[str, str, str]:
        """(esquema efetivo, ui_font, digit_font): se não mudou, trocar o tema não tem o que fazer."""
        return (self.scheme, self.ui_font, self.digit_font)

    def px(self, n: float) -> int:
        return max(1, round(n * self.scale))


_current = Theme()
_GENERATION = 0  # sobe a cada ``apply``: widgets guardam só este número para saber se o desenho ficou velho


def generation() -> int:
    """Versão do tema/fonte/DPI aplicados (muda a cada ``apply``)."""
    return _GENERATION


def current() -> Theme:
    return _current


def palette() -> Palette:
    return _current.p


def px(n: float) -> int:
    return _current.px(n)


def font(kind: str = "base") -> str:
    """Nome da fonte nomeada (``base``, ``bold``, ``small``, ``title``, ``big``, ``key``, ``dial``, ``mono``)."""
    if _current.fonts_ready and kind in _FONT_NAMES:
        return _FONT_NAMES[kind]
    return "TkFixedFont" if kind == "mono" else "TkDefaultFont"


def chip_color(color_key: str) -> str:
    p = _current.p
    return {"gray": p.dot_gray, "yellow": p.dot_yellow, "green": p.dot_green, "red": p.dot_red}.get(color_key, p.dot_gray)


# ---------------------------------------------------------------- aplicação
# ``tkfont.Font(exists=False)`` apaga a fonte no Tcl quando o objeto Python é coletado: guardamos as referências
# pelo tempo de vida do processo, senão os widgets que usam "SfBase" etc. voltam à fonte padrão do Tk.
_FONT_REFS: dict[str, tkfont.Font] = {}


def _named_font(root: tk.Misc, name: str, **opts: object) -> tkfont.Font:
    """Cria ou reconfigura a fonte nomeada ``name``. Idempotente: se já temos o ``Font`` deste ``root``, só ``configure``
    (recriar o objeto deixaria o antigo ser coletado, e ele apagaria a fonte no Tcl)."""
    old = _FONT_REFS.get(name)
    if old is not None and getattr(old, "_tk", None) is root.tk:
        try:
            old.configure(**opts)
            return old
        except tk.TclError:
            pass
    if old is not None:
        # Fonte Tcl apagada por fora (ou de outro root): o ``__del__`` do Font antigo apagaria a nova de mesmo nome.
        try:
            old.delete_font = False
        except AttributeError:
            pass
    try:
        f = tkfont.Font(root=root, name=name, exists=True)
        f.configure(**opts)
    except tk.TclError:
        f = tkfont.Font(root=root, name=name, exists=False, **opts)
    _FONT_REFS[name] = f
    return f


_WARNED_FONTS: set[str] = set()


def _chosen_family(choice: str, families: set[str]) -> str | None:
    """Família embutida de ``ui_font``/``digit_font`` (``None`` em "system", valor inválido ou fonte ausente, com aviso único)."""
    name = FONT_FAMILIES.get(choice)
    if name is None:
        return None
    if name in families:
        return name
    if name not in _WARNED_FONTS:
        _WARNED_FONTS.add(name)
        log.warning("Fonte %r não encontrada; usando a fonte do sistema.", name)
    return None


def _setup_fonts(root: tk.Misc, theme: Theme, ui_font: str = "system", digit_font: str = "system") -> None:
    global _BUNDLED_LOADED
    if not _BUNDLED_LOADED:
        _BUNDLED_LOADED = True
        load_bundled_fonts()
    families = set(tkfont.families(root))
    spec = _gsettings("font-name") or ""
    family, size = _parse_font(spec, families)
    preferred = os.environ.get("SOFTPHONE_FONT", PREFERRED_FAMILY).strip()
    chosen = _chosen_family(ui_font, families)
    if preferred and preferred in families:
        family = preferred
    elif chosen:
        family = chosen
    elif family is None:
        if not any(f in families for f in _FALLBACK_FAMILIES):
            log.warning(
                "Este Tk não oferece fontes do sistema (sem Xft: só fontes X11 bitmap). Para o visual completo use "
                "o Python do sistema com Tk/Xft: sudo apt install python3-tk e rode /usr/bin/python3 -m softphone (o pacote tk do conda é build noxft)."
            )
        family = next((f for f in _FALLBACK_FAMILIES if f in families), tkfont.nametofont("TkDefaultFont", root=root).actual("family"))
    size = size or 10.0
    factor = 1.0
    raw = _gsettings("text-scaling-factor")
    try:
        factor = float(raw) if raw else 1.0
    except ValueError:
        factor = 1.0
    size = max(9.0, min(13.0, size)) * max(0.75, min(2.0, factor))
    base = round(size)
    for n in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkTooltipFont", "TkIconFont"):
        _named_font(root, n, family=family, size=base)
    _named_font(root, "TkHeadingFont", family=family, size=base, weight="bold")
    _named_font(root, "TkCaptionFont", family=family, size=base, weight="bold")
    _named_font(root, "TkSmallCaptionFont", family=family, size=base - 1)
    mono_spec = _gsettings("monospace-font-name") or ""
    mono, mono_size = _parse_font(mono_spec, families)
    if preferred and preferred in families and "mono" in preferred.lower():
        mono, mono_size = preferred, max(mono_size or 10.0, 12.0)  # mesma família monoespaçada da interface
    chosen_digits = _chosen_family(digit_font, families)  # as três opções embutidas são monoespaçadas
    if chosen_digits and not (preferred and preferred in families and "mono" in preferred.lower()):
        mono, mono_size = chosen_digits, max(mono_size or 10.0, 12.0)
    if mono is None:
        mono = next((f for f in _DIGIT_FAMILIES if f in families), None)
    digits = chosen_digits or next((f for f in _DIGIT_FAMILIES if f in families), mono or family)
    digit_size = max(16, min(22, base + 8))  # ~24 px a 96 dpi
    if mono:
        _named_font(root, "TkFixedFont", family=mono, size=max(9, round(mono_size or base)))
    _named_font(root, _FONT_NAMES["base"], family=family, size=base)
    _named_font(root, _FONT_NAMES["bold"], family=family, size=base, weight="bold")
    _named_font(root, _FONT_NAMES["small"], family=family, size=max(8, base - 1))
    _named_font(root, _FONT_NAMES["small_bold"], family=family, size=max(8, base - 1), weight="bold")
    _named_font(root, _FONT_NAMES["title"], family=family, size=base + 3, weight="bold")
    _named_font(root, _FONT_NAMES["big"], family=family, size=base + 6, weight="bold")
    _named_font(root, _FONT_NAMES["key"], family=digits, size=digit_size)
    _named_font(root, _FONT_NAMES["dial"], family=digits, size=digit_size)
    _named_font(root, _FONT_NAMES["mono"], family=mono or "TkFixedFont", size=max(9, round(mono_size or base) - 1))
    theme.fonts_ready = True


ASSETS_DIR = Path(__file__).resolve().parent / "assets"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def set_window_icon(root: tk.Tk) -> list[tk.PhotoImage]:
    """Define o ícone da janela/barra de tarefas. Devolve as imagens (o chamador deve guardá-las). Falha em silêncio."""
    images: list[tk.PhotoImage] = []
    try:
        for n in ICON_SIZES:
            f = ASSETS_DIR / f"icon-{n}.png"
            if f.is_file():
                images.append(tk.PhotoImage(master=root, file=str(f)))
        if images:
            root.iconphoto(True, *images)
    except tk.TclError:
        log.debug("Não foi possível definir o ícone da janela", exc_info=True)
    return images


def apply(root: tk.Tk, scheme: str | None = None, ui_font: str = "system", digit_font: str = "system") -> Theme:
    """Instala o tema (idempotente). Deve ser chamado logo após criar a ``Tk``.

    ``ui_font`` e ``digit_font``: valores de ``config.models.VALID_FONTS``; "system" (padrão desta função) mantém as fontes do sistema.
    """
    global _current, _GENERATION
    _GENERATION += 1
    theme = Theme(scheme or detect_scheme())
    theme.ui_font, theme.digit_font = ui_font, digit_font
    _current = theme
    p = theme.p
    try:  # medidas em pixels escalam com o DPI efetivo (96 dpi -> 1.0); limitado por segurança
        dpi = float(root.winfo_fpixels("1i"))
        theme.scale = max(1.0, min(2.5, dpi / 96.0))
    except (tk.TclError, ValueError):
        theme.scale = 1.0
    _setup_fonts(root, theme, ui_font, digit_font)
    f = _FONT_NAMES
    s = ttk.Style(root)
    if "clam" in s.theme_names():
        s.theme_use("clam")
    root.configure(background=p.bg)

    # opções dos widgets tk (menus, texto, popdown do combobox, diálogos padrão do Tk)
    for pattern, value in {
        "*Menu.background": p.surface, "*Menu.foreground": p.fg, "*Menu.activeBackground": p.accent,
        "*Menu.activeForeground": p.on_accent, "*Menu.relief": "flat", "*Menu.borderWidth": 0,
        "*Menu.disabledForeground": p.muted, "*Menu.font": f["base"],
        "*Toplevel.background": p.bg, "*Text.background": p.surface, "*Text.foreground": p.fg,
        "*Text.insertBackground": p.fg, "*Text.selectBackground": p.select_bg, "*Text.selectForeground": p.fg,
        "*Text.relief": "flat", "*Text.highlightThickness": 1, "*Text.highlightBackground": p.border,
        "*TCombobox*Listbox.background": p.surface, "*TCombobox*Listbox.foreground": p.fg,
        "*TCombobox*Listbox.selectBackground": p.accent, "*TCombobox*Listbox.selectForeground": p.on_accent,
        "*TCombobox*Listbox.font": f["base"], "*TCombobox*Listbox.relief": "flat",
        "*TCombobox*Listbox.borderWidth": 0, "*TCombobox*Listbox.highlightThickness": 0,
        "*Listbox.background": p.surface, "*Listbox.foreground": p.fg,
        "*Listbox.selectBackground": p.accent, "*Listbox.selectForeground": p.on_accent,
    }.items():
        root.option_add(pattern, value, "userDefault")

    s.configure(
        ".", background=p.bg, foreground=p.fg, font=f["base"], bordercolor=p.border, darkcolor=p.border,
        lightcolor=p.border, troughcolor=p.disabled_bg, focuscolor=p.accent_line, selectbackground=p.select_bg,
        selectforeground=p.fg, insertcolor=p.fg, fieldbackground=p.surface, relief="flat",
    )
    s.map(".", foreground=[("disabled", p.muted)])

    # ---- rótulos e molduras
    s.configure("TFrame", background=p.bg)
    s.configure("TLabel", background=p.bg, foreground=p.fg)
    s.configure("Muted.TLabel", foreground=p.muted)
    s.configure("Small.TLabel", foreground=p.muted, font=f["small"])
    s.configure("Heading.TLabel", font=f["title"])
    s.configure("Section.TLabel", font=f["small_bold"], foreground=p.muted)
    s.configure("Error.TLabel", foreground=p.danger_text)
    s.configure("TSeparator", background=p.border)
    s.configure("TLabelframe", background=p.bg)
    s.configure("Surface.TFrame", background=p.surface)

    # ---- botões (planos; cores semânticas)
    def button(name: str, bg: str, fg: str, hover: str, pressed: str, border: str | None = None, *, padding=None, font_=None) -> None:
        border = border or bg
        opts = dict(
            background=bg, foreground=fg, bordercolor=border, lightcolor=bg, darkcolor=bg, focuscolor=bg,
            relief="flat", borderwidth=1, padding=padding or (theme.px(14), theme.px(7)), anchor="center",
        )
        if font_:
            opts["font"] = font_
        s.configure(name, **opts)
        s.map(
            name,
            background=[("disabled", p.disabled_bg), ("pressed", pressed), ("active", hover)],
            foreground=[("disabled", p.muted)],
            bordercolor=[("disabled", p.disabled_bg), ("focus", p.accent_line), ("!focus", border)],
            lightcolor=[("disabled", p.disabled_bg), ("pressed", pressed), ("active", hover)],
            darkcolor=[("disabled", p.disabled_bg), ("pressed", pressed), ("active", hover)],
        )

    dark = theme.scheme == DARK

    for name, variant in (
        ("TButton", "neutral"), ("Accent.TButton", "accent"), ("Success.TButton", "success"),
        ("Danger.TButton", "danger"), ("Warning.TButton", "warning"), ("DangerSoft.TButton", "danger_soft"),
    ):
        bc = button_colors(variant, p)
        button(name, bc.bg, bc.fg, bc.hover, bc.pressed, bc.border, font_=f["bold"] if variant in _FILLED_VARIANTS else None)

    # ---- campos
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        s.configure(
            name, fieldbackground=p.surface, foreground=p.fg, background=p.surface, bordercolor=p.border,
            lightcolor=p.surface, darkcolor=p.surface, insertcolor=p.fg, padding=(theme.px(8), theme.px(6)),
            arrowcolor=p.muted, selectbackground=p.select_bg, selectforeground=p.fg, relief="flat",
        )
        s.map(
            name,
            bordercolor=[("focus", p.accent_line), ("hover", mix(p.border, p.fg, 0.3))],
            lightcolor=[("focus", p.accent_line)], darkcolor=[("focus", p.accent_line)],
            fieldbackground=[("disabled", p.disabled_bg), ("readonly", p.surface)],
            foreground=[("disabled", p.muted)], arrowcolor=[("disabled", p.border), ("active", p.fg)],
            background=[("active", p.surface_alt), ("readonly", p.surface)],
        )

    # ---- check/radio
    for name in ("TCheckbutton", "TRadiobutton"):
        s.configure(
            name, background=p.bg, foreground=p.fg, indicatorbackground=p.surface, indicatorforeground=p.on_accent,
            upperbordercolor=p.border, lowerbordercolor=p.border, indicatorsize=theme.px(16),
            padding=(theme.px(4), theme.px(3)), focuscolor=p.bg,
        )
        s.map(
            name,
            indicatorbackground=[("selected", p.accent), ("pressed", p.surface_alt), ("disabled", p.disabled_bg)],
            upperbordercolor=[("selected", p.accent_line_soft), ("focus", p.accent_line)],
            lowerbordercolor=[("selected", p.accent_line_soft), ("focus", p.accent_line)],
            background=[("active", p.bg)],
        )

    # ---- abas: as abas nativas ficam escondidas; quem as mostra é o PillTabs (widgets.py)
    s.layout("Hidden.TNotebook.Tab", [])
    s.configure(
        "Hidden.TNotebook", background=p.bg, borderwidth=0, tabmargins=0, padding=0,
        lightcolor=p.bg, darkcolor=p.bg, bordercolor=p.bg,
    )
    s.configure("TNotebook", background=p.bg, borderwidth=0, lightcolor=p.bg, darkcolor=p.bg, bordercolor=p.bg)

    # ---- listas
    s.configure(
        "Treeview", background=p.surface, fieldbackground=p.surface, foreground=p.fg, rowheight=theme.px(32),
        borderwidth=1, bordercolor=p.border, lightcolor=p.surface, darkcolor=p.surface, relief="flat",
    )
    s.configure(
        "Treeview.Heading", background=p.surface_alt, foreground=p.muted, font=f["small_bold"], relief="flat",
        padding=(theme.px(10), theme.px(7)), borderwidth=0, bordercolor=p.border, lightcolor=p.surface_alt, darkcolor=p.surface_alt,
    )
    s.map("Treeview.Heading", background=[("active", mix(p.surface_alt, p.fg, 0.06))])
    # (Tk 8.6: tags de linha anulam a cor de seleção se o mapa do estilo não for explícito.)
    s.map("Treeview", background=[("selected", p.select_bg)], foreground=[("selected", p.fg)])
    s.configure("Treeview.Item", padding=(theme.px(6), 0))

    # ---- barras de rolagem finas
    for orient, side in (("Vertical", "ns"), ("Horizontal", "ew")):
        name = f"{orient}.Scrollbar"
        s.layout(f"{orient}.TScrollbar", [(f"{name}.trough", {"sticky": side, "children": [(f"{name}.thumb", {"expand": "1", "sticky": "nswe"})]})])
    s.configure(
        "TScrollbar", background=mix(p.surface, p.fg, 0.22), troughcolor=p.surface, bordercolor=p.surface,
        lightcolor=mix(p.surface, p.fg, 0.22), darkcolor=mix(p.surface, p.fg, 0.22), arrowsize=theme.px(12), gripcount=0, relief="flat",
    )
    s.map("TScrollbar", background=[("pressed", p.accent_line_soft), ("active", mix(p.surface, p.fg, 0.4))],
          lightcolor=[("pressed", p.accent_line_soft), ("active", mix(p.surface, p.fg, 0.4))],
          darkcolor=[("pressed", p.accent_line_soft), ("active", mix(p.surface, p.fg, 0.4))])

    # ---- barra de status e chips
    s.configure("MenuBar.TFrame", background=p.surface_alt)
    s.configure("MenuBar.TLabel", background=p.surface_alt, foreground=p.fg)
    menu_hover = mix(p.surface_alt, p.fg, 0.12)
    s.configure(
        "MenuBar.TMenubutton", background=p.surface_alt, foreground=p.fg, borderwidth=0, relief="flat",
        padding=(theme.px(10), theme.px(5)), focuscolor=p.surface_alt,
    )
    s.layout(  # sem o indicador (setinha) do Menubutton: só o rótulo
        "MenuBar.TMenubutton",
        [("Menubutton.border", {"sticky": "nswe", "children": [("Menubutton.focus", {"sticky": "nswe", "children": [
            ("Menubutton.padding", {"sticky": "nswe", "children": [("Menubutton.label", {"side": "left", "sticky": ""})]})]})]})],
    )
    s.map(
        "MenuBar.TMenubutton",
        background=[("active", menu_hover), ("pressed", menu_hover)],
        foreground=[("disabled", p.muted)],
    )
    s.configure("Status.TFrame", background=p.surface_alt)
    s.configure("Status.TLabel", background=p.surface_alt, foreground=p.muted)
    s.configure("Chip.TFrame", background=p.surface, relief="solid", borderwidth=1, bordercolor=p.border, lightcolor=p.border, darkcolor=p.border)
    s.configure("Chip.TLabel", background=p.surface, foreground=p.fg)
    s.configure("ChipHover.TFrame", background=mix(p.surface, p.fg, 0.08), relief="solid", borderwidth=1, bordercolor=p.border, lightcolor=p.border, darkcolor=p.border)
    s.configure("ChipHover.TLabel", background=mix(p.surface, p.fg, 0.08), foreground=p.fg)

    # ---- banner de call waiting
    banner_bg, banner_fg = p.warning, on_color(p.warning)
    s.configure("Banner.TFrame", background=banner_bg)
    s.configure("Banner.TLabel", background=banner_bg, foreground=banner_fg, font=f["bold"])
    s.configure("BannerIcon.TLabel", background=banner_bg, foreground=banner_fg, font=f["title"])

    # ---- cartões de chamada
    tint = {"Row": p.surface, "Active": mix(p.surface, p.success, 0.14 if not dark else 0.22),
            "Wait": mix(p.surface, p.warning, 0.22 if not dark else 0.24), "Held": mix(p.surface, p.info, 0.10 if not dark else 0.2)}
    stripe = {"Row": p.border, "Active": p.success, "Wait": p.warning, "Held": p.info}
    for v, bg in tint.items():
        border = mix(bg, p.fg, 0.14)
        s.configure(f"{v}Card.TFrame", background=bg, relief="solid", borderwidth=1, bordercolor=border, lightcolor=border, darkcolor=border)
        s.configure(f"{v}Body.TFrame", background=bg)
        s.configure(f"{v}Stripe.TFrame", background=stripe[v])
        s.configure(f"{v}Card.TLabel", background=bg, foreground=p.fg)
        s.configure(f"{v}Title.TLabel", background=bg, foreground=p.fg, font=f["title"])
        s.configure(f"{v}Timer.TLabel", background=bg, foreground=p.fg, font=f["title"])
        s.configure(f"{v}Muted.TLabel", background=bg, foreground=p.muted)
    for name, color in (("Active", p.success), ("Wait", p.warning), ("Held", p.info), ("Row", p.border)):
        s.configure(f"{name}Badge.TLabel", background=color, foreground=on_color(color), font=f["small_bold"], padding=(theme.px(8), theme.px(2)))
    return theme


def reapply(root: tk.Tk, scheme: str | None, ui_font: str = "system", digit_font: str = "system") -> bool:
    """Troca tema e fontes ao vivo. ``scheme``: ``light``/``dark``; qualquer outro valor (``system``, ``None``) reavalia o
    tema do sistema agora (``SOFTPHONE_THEME`` só vale nesse modo). Devolve ``False`` se nada mudou."""
    _GS_CACHE.clear()  # "Sistema" é reavaliado a cada salvamento
    effective = scheme if scheme in (LIGHT, DARK) else detect_scheme()
    if _current.fonts_ready and _current.key == (effective, ui_font, digit_font):
        return False
    apply(root, effective, ui_font, digit_font)
    _restyle_native(root)
    for w in _walk(root):
        try:
            w.event_generate("<<ThemeChanged>>")
        except tk.TclError:
            pass
    try:
        root.update_idletasks()
    except tk.TclError:
        pass
    return True


def _walk(widget: tk.Misc):
    yield widget
    try:
        children = widget.winfo_children()
    except tk.TclError:
        return
    for child in children:
        yield from _walk(child)


def _restyle_native(root: tk.Misc) -> None:
    """Repinta os widgets ``tk`` nativos já criados (eles só leem o banco de opções ao nascer)."""
    p = palette()
    for w in _walk(root):
        try:
            cls = w.winfo_class()
            if cls in ("Tk", "Toplevel"):
                w.configure(background=p.bg)
            elif cls == "Menu":
                w.configure(
                    background=p.surface, foreground=p.fg, activebackground=p.accent, activeforeground=p.on_accent,
                    disabledforeground=p.muted, font=font("base"),
                )
            elif cls == "Text":
                style_text(w)  # type: ignore[arg-type]
            elif cls == "Listbox":  # inclui o popdown do Combobox (``<cb>.popdown.f.l``), se já foi criado
                w.configure(
                    background=p.surface, foreground=p.fg, selectbackground=p.accent, selectforeground=p.on_accent,
                    font=font("base"),
                )
            elif cls == "ComboboxPopdown":
                w.configure(background=p.surface)
            elif cls == "TCombobox":
                _restyle_combo_popdown(root, str(w), p)
            elif cls == "Treeview":
                setup_tree(w)  # type: ignore[arg-type]
        except tk.TclError:
            log.debug("Não foi possível repintar %s", w, exc_info=True)


def _restyle_combo_popdown(root: tk.Misc, cb: str, p: Palette) -> None:
    """O popdown do Combobox é criado pelo Tcl e ``winfo_children()`` não o lista: repinta por caminho."""
    call = root.tk.call
    try:
        if not call("winfo", "exists", f"{cb}.popdown"):
            return
        call(f"{cb}.popdown", "configure", "-background", p.surface)
        lst = f"{cb}.popdown.f.l"
        if call("winfo", "exists", lst):
            call(
                lst, "configure", "-background", p.surface, "-foreground", p.fg, "-selectbackground", p.accent,
                "-selectforeground", p.on_accent, "-font", _FONT_NAMES["base"] if _current.fonts_ready else "TkDefaultFont",
            )
    except tk.TclError:
        log.debug("Não foi possível repintar o popdown de %s", cb, exc_info=True)


# ---------------------------------------------------------------- utilidades de widgets
def setup_tree(tree: ttk.Treeview) -> None:
    """Tags de zebra (``odd``/``even``) e de linha perdida (``missed``)."""
    p = palette()
    tree.tag_configure("even", background=p.surface)
    tree.tag_configure("odd", background=p.zebra)
    tree.tag_configure("missed", foreground=p.danger_text)


def stripe(tree: ttk.Treeview) -> None:
    """Reaplica a zebra às linhas atuais (chame depois de recarregar a lista)."""
    for i, iid in enumerate(tree.get_children("")):
        tags = [t for t in tree.item(iid, "tags") if t not in ("odd", "even")]
        tags.append("odd" if i % 2 else "even")
        tree.item(iid, tags=tags)


def style_text(widget: tk.Text) -> None:
    p = palette()
    widget.configure(
        background=p.surface, foreground=p.fg, insertbackground=p.fg, selectbackground=p.select_bg,
        selectforeground=p.fg, relief="flat", borderwidth=0, highlightthickness=1, highlightbackground=p.border,
        highlightcolor=p.accent_line, padx=px(8), pady=px(6), font=font("mono"),
    )


def window_style(win: tk.Toplevel, master: tk.Misc, *, resizable: bool = True) -> None:
    """Janela secundária não modal. No Windows um ``transient`` perde os botões minimizar/maximizar, então lá ela
    fica como janela comum; nos demais sistemas continua transient (sempre à frente da principal)."""
    if sys.platform != "win32":
        win.transient(master.winfo_toplevel())
    win.resizable(resizable, resizable)


def setup_dialog(win: tk.Toplevel, parent: tk.Misc | None = None) -> None:
    """Fundo do tema e posição centralizada sobre a janela pai (chame ao fim do ``__init__``)."""
    win.configure(background=palette().bg)
    try:
        win.update_idletasks()
        parent = parent.winfo_toplevel() if parent is not None else win.master
        w = max(win.winfo_reqwidth(), win.winfo_width() if win.winfo_width() > 1 else 0)
        h = max(win.winfo_reqheight(), win.winfo_height() if win.winfo_height() > 1 else 0)
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
        x = max(0, min(x, win.winfo_screenwidth() - w))
        y = max(0, min(y, win.winfo_screenheight() - h - 40))
        win.geometry(f"+{x}+{y}")
    except tk.TclError:
        pass
