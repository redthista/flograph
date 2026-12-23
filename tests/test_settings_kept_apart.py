"""The tests must never reach the settings of whoever runs them."""
from pathlib import Path

from PySide6.QtCore import QSettings


def test_settings_opened_in_a_test_are_not_the_real_ones():
    from flograph.ui import mainwindow

    for settings in (QSettings("flograph", "flograph"), QSettings(),
                     mainwindow.QSettings("flograph", "flograph")):
        where = Path(settings.fileName())
        assert where.parent.name.startswith("flograph-test-settings-"), where


def test_a_file_a_test_names_itself_is_used(tmp_path):
    path = tmp_path / "mine.ini"
    QSettings(str(path), QSettings.IniFormat).setValue("a", 1)
    assert Path(QSettings(str(path), QSettings.IniFormat).fileName()) == path
