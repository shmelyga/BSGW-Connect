"""Real Tk geometry smoke with EDMC's nb.Frame spacer behavior."""
import importlib
import os
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:
    if os.environ.get("BSGW_REQUIRE_TK") == "1":
        raise
    raise unittest.SkipTest("Tk not installed in headless server test environment")

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" if (ROOT / "plugins").is_dir() else ROOT))


class EDMCFrame(ttk.Frame):
    # EDMC myNotebook.Frame automatically creates a gridded top spacer.
    def __init__(self, master=None, **kw):
        super().__init__(master, **kw)
        ttk.Frame(self).grid(pady=5)


class FakeConfig:
    def __init__(self):
        self.values = {}

    def get_int(self, key):
        return int(self.values.get(key, 0))

    def get_str(self, key):
        return str(self.values.get(key, ""))

    def set(self, key, value):
        self.values[key] = value


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class PrefsSmoke(unittest.TestCase):
    def test_create_main_and_preferences_and_switch_pages(self):
        try:
            root = tk.Tk()
        except tk.TclError:
            if os.environ.get("BSGW_REQUIRE_TK") == "1":
                raise
            self.skipTest("Tk display unavailable")
        root.withdraw()
        config = FakeConfig()
        nb = types.SimpleNamespace(Frame=EDMCFrame, Button=ttk.Button,
                                   Label=ttk.Label, Checkbutton=ttk.Checkbutton,
                                   EntryMenu=ttk.Entry)
        previous = sys.modules.pop("BSGWConnect.load", None)
        try:
            with patch.dict(sys.modules, {"myNotebook": nb, "config": types.SimpleNamespace(config=config)}):
                plugin = importlib.import_module("BSGWConnect.load")
                plugin._updater = plugin.ManualUpdateChecker(plugin.VERSION, fetch=lambda: b"[]")
                main = plugin.plugin_app(root)
                main.pack()
                self.assertIsInstance(main, tk.Frame)
                self.assertTrue(any(isinstance(w, tk.Button) and w.cget("text") == "BSGW Connect" for w in descendants(main)))
                self.assertTrue(any(isinstance(w, tk.Label) and w.cget("text") == "v" + plugin.VERSION for w in descendants(main)))
                # A transient child cannot be mapped while its parent is withdrawn.
                # Exercise the actual visible EDMC window, not a hidden parent.
                root.geometry("1200x800")
                root.deiconify()
                root.update()
                plugin._open_control(root)
                root.update()
                control=plugin._CONTROL
                self.assertTrue(control.winfo_ismapped(),"Connect control must be visible")
                labels=[w.cget("text") for w in descendants(control) if isinstance(w,(ttk.Label,ttk.Checkbutton,ttk.Button,tk.Label,tk.Checkbutton,tk.Button))]
                self.assertIn("Мои стройки",labels)
                self.assertIn("Добавить / открепить стройку",labels)
                join=next(w for w in descendants(control) if isinstance(w,(ttk.Checkbutton,tk.Checkbutton)) and w.cget("text")=="Добавить / открепить стройку")
                find=next(w for w in descendants(control) if isinstance(w,(ttk.Button,tk.Button)) and w.cget("text")=="Найти стройки")
                self.assertFalse(find.winfo_ismapped())
                join.invoke()
                root.update()
                self.assertTrue(find.winfo_ismapped())
                join.invoke()
                root.update()
                self.assertNotIn("Источник задачи",labels)
                manual=next(w for w in descendants(control) if isinstance(w,(ttk.Label,tk.Label)) and w.cget("text")=="MarketID")
                self.assertFalse(manual.winfo_ismapped())
                advanced=next(w for w in descendants(control) if isinstance(w,(ttk.Checkbutton,tk.Checkbutton)) and "Ручная цель" in w.cget("text"))
                advanced.invoke()
                root.update()
                self.assertTrue(manual.winfo_ismapped())
                control.destroy()
                prefs = plugin.plugin_prefs(root, "", False)
                prefs.pack(fill="both", expand=True)
                root.geometry("1200x800")
                root.deiconify()
                root.update()
                home = next(w for w in descendants(prefs) if isinstance(w, ttk.Button) and w.cget("text") == "Колонизация")
                self.assertLess(home.winfo_width(), 500)
                def button(label):
                    return next(w for w in descendants(prefs) if isinstance(w, ttk.Button) and w.cget("text") == label)
                for label in ("Колонизация", "Отображение и цель HUD", "Назад"):
                    button(label).invoke()
                    root.update_idletasks()
                for label in ("Передача данных","Обновления","Диагностика","Подключение"):
                    button(label).invoke()
                    root.update_idletasks()
                    next(w for w in descendants(prefs) if isinstance(w,(ttk.Button,tk.Button)) and w.cget("text")=="Назад" and w.winfo_ismapped()).invoke()
                    root.update_idletasks()
                plugin.prefs_changed("", False)
                self.assertEqual(config.get_int(plugin._PAUSED), 0)
                self.assertEqual(config.get_int(plugin._ENABLED), 0)
                prefs.destroy()
                root.update()
        finally:
            sys.modules.pop("BSGWConnect.load", None)
            if previous is not None:
                sys.modules["BSGWConnect.load"] = previous
            root.destroy()


if __name__ == "__main__":
    unittest.main()
