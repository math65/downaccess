"""Navigation au clavier, focus et identification de la version."""
from unittest.mock import Mock

import pytest

wx = pytest.importorskip("wx")

from app.ui import main_window as mw
from app.ui.download_list import DownloadList
from app.version import __version__

pytestmark = pytest.mark.gui


@pytest.mark.parametrize(("active", "count"), [(True, 0), (True, 2), (False, 1)])
def test_retour_focus_apres_dialogue(active, count):
    window = Mock()
    window.IsActive.return_value = active
    window.download_list.count.return_value = count
    mw.MainWindow._focus_queue(window)
    assert window.download_list.SetFocus.called == (active and count > 0)
    assert window.lbl_empty.SetFocus.called == (active and count == 0)


def test_a_propos_annonce_la_version_et_retablit_le_focus(monkeypatch):
    window = Mock()
    monkeypatch.setattr(wx, "MessageBox", Mock())
    monkeypatch.setattr(wx, "CallAfter", Mock())
    mw.MainWindow._on_about(window, None)
    assert wx.MessageBox.call_args.args[0].startswith(f"DownAccess {__version__}\n")
    wx.CallAfter.assert_called_once_with(window._focus_queue)


def test_mise_a_jour_focus_sur_annuler():
    dialog = Mock()
    mw._AppDownloadDialog.focus_cancel(dialog)
    dialog._btn_cancel.SetFocus.assert_called_once()
    dialog._gauge.SetFocus.assert_not_called()


@pytest.mark.parametrize("key", [wx.WXK_LEFT, wx.WXK_RIGHT, wx.WXK_UP, wx.WXK_DOWN])
def test_navigation_tableau_nvda_preservee(monkeypatch, key):
    monkeypatch.setattr(mw.speech, "is_screen_reader_active", lambda: True)
    table, event = Mock(), Mock()
    event.GetKeyCode.return_value = key
    event.HasAnyModifiers.return_value = True
    DownloadList._on_key_down(table, event)
    event.Skip.assert_called_once()
    table.move_column.assert_not_called()
