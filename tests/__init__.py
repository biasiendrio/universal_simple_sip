

# Um Tk destruído mas preso num ciclo de referências, se coletado numa thread secundária de outro teste, aborta
# o processo (Tcl_AsyncDelete). Depois de cada destroy, coletamos o lixo na thread principal.
import gc as _gc
import unittest as _unittest

try:
    import tkinter as _tkinter
except ImportError:
    pass
else:
    _destroyed = [False]
    _destroy, _run = _tkinter.Tk.destroy, _unittest.TestCase.run

    def _tracked_destroy(self):
        _destroyed[0] = True
        _destroy(self)

    def _collecting_run(self, result=None):
        if _destroyed[0]:
            _destroyed[0] = False
            _gc.collect()
        return _run(self, result)

    _tkinter.Tk.destroy = _tracked_destroy
    _unittest.TestCase.run = _collecting_run
