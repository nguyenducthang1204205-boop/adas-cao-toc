"""Giao diện tối (dark theme) cho màn hình giám sát."""

LEVEL_STYLE = {
    "safe": ("#1f9d55", "#ffffff", "AN TOÀN"),
    "warning": ("#ffb020", "#1a1a1a", "CẢNH BÁO"),
    "danger": ("#eb3b3b", "#ffffff", "NGUY HIỂM"),
    "idle": ("#2a3340", "#9fb0c2", "CHƯA CHẠY"),
}

STYLESHEET = """
QWidget {
    background-color: #0f141a;
    color: #dde5ee;
    font-family: "Segoe UI";
    font-size: 10pt;
}
QMainWindow::separator { background: #1c2530; width: 4px; }
QToolBar {
    background: #151c24;
    border-bottom: 1px solid #243040;
    spacing: 6px;
    padding: 4px;
}
QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 10px;
    color: #dde5ee;
}
QToolButton:hover { background: #1f2a36; border-color: #2d3b4b; }
QToolButton:checked { background: #1d4f7a; border-color: #2f76b3; }
QToolButton:disabled { color: #5a6878; }
QGroupBox {
    border: 1px solid #243040;
    border-radius: 8px;
    margin-top: 14px;
    padding: 10px 8px 8px 8px;
    background: #131a22;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #7fb3e6;
    font-weight: 600;
}
QLabel#muted { color: #8a9bb0; }
QLabel#bigValue { font-size: 26pt; font-weight: 700; }
QLabel#levelBanner {
    border-radius: 8px;
    font-size: 16pt;
    font-weight: 800;
    padding: 8px;
}
QPushButton {
    background: #1d2833;
    border: 1px solid #2d3b4b;
    border-radius: 6px;
    padding: 6px 12px;
}
QPushButton:hover { background: #253444; }
QPushButton:pressed { background: #1a4a73; }
QPushButton#primary { background: #1d6fb8; border-color: #2f86d6; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #2380d4; }
QPushButton#chip {
    border-radius: 12px;
    padding: 4px 10px;
    font-size: 9pt;
    background: #18222d;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
    background: #0b1016;
    border: 1px solid #2d3b4b;
    border-radius: 6px;
    padding: 4px 6px;
    selection-background-color: #1d6fb8;
}
QTextBrowser {
    background: #0b1016;
    border: 1px solid #243040;
    border-radius: 6px;
}
QSlider::groove:horizontal { height: 6px; background: #243040; border-radius: 3px; }
QSlider::sub-page:horizontal { background: #2f86d6; border-radius: 3px; }
QSlider::handle:horizontal {
    background: #e8f1fa; width: 16px; margin: -6px 0; border-radius: 8px;
}
QTabWidget::pane { border: 1px solid #243040; border-radius: 6px; top: -1px; }
QTabBar::tab {
    background: #151c24; padding: 7px 14px; border: 1px solid #243040;
    border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px;
    margin-right: 2px; color: #9fb0c2;
}
QTabBar::tab:selected { background: #1d2833; color: #ffffff; }
QTableWidget {
    background: #0b1016; gridline-color: #1c2530; border: 1px solid #243040;
    border-radius: 6px;
}
QTableWidget::item { padding: 2px 6px; border: none; }
QTableWidget::item:selected { background: #1d4f7a; color: #ffffff; }
QHeaderView::section {
    background: #151c24; color: #9fb0c2; border: none; padding: 5px;
    border-right: 1px solid #243040;
}
QProgressBar {
    background: #0b1016; border: 1px solid #243040; border-radius: 4px; height: 8px;
    text-align: center; font-size: 8pt;
}
QProgressBar::chunk { background: #2f86d6; border-radius: 4px; }
QStatusBar { background: #151c24; color: #9fb0c2; border-top: 1px solid #243040; }
QCheckBox::indicator { width: 16px; height: 16px; }
QScrollBar:vertical { background: #0f141a; width: 10px; }
QScrollBar::handle:vertical { background: #2d3b4b; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QScrollArea { background: transparent; }
"""
