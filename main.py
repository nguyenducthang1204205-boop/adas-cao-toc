"""
Hệ thống cảnh báo khoảng cách an toàn giữa các phương tiện trên cao tốc
thời gian thực ứng dụng YOLOv11 và thị giác máy tính.

Chạy:
    python main.py                       # mở giao diện
    python main.py --source video.mp4    # mở giao diện và chạy ngay video
    python main.py --source 0            # camera USB số 0
    python main.py --source rtsp://...   # camera IP
"""

import argparse
import sys
from pathlib import Path

# Cho phép chạy từ thư mục bất kỳ
sys.path.insert(0, str(Path(__file__).resolve().parent))


INSTANCE_KEY = "adas-highway-safety-single-instance"


def _single_instance():
    """Trả về QLocalServer nếu đây là phiên bản đầu tiên, None nếu đã có phiên bản khác đang chạy."""
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(300):
        sock.disconnectFromServer()
        return None
    # Không kết nối được: tên còn sót lại từ lần chạy bị treo/tắt ngang thì dọn đi
    QLocalServer.removeServer(INSTANCE_KEY)
    server = QLocalServer()
    server.listen(INSTANCE_KEY)
    return server


def main():
    parser = argparse.ArgumentParser(description="ADAS - cảnh báo khoảng cách an toàn trên cao tốc")
    parser.add_argument("--source", help="File video/ảnh, chỉ số camera hoặc URL RTSP")
    args = parser.parse_args()

    from PySide6.QtWidgets import QApplication
    from adas.config import AppConfig
    from gui.main_window import MainWindow
    from gui.styles import STYLESHEET

    app = QApplication(sys.argv)
    app.setApplicationName("ADAS Highway Safety")
    app.setStyleSheet(STYLESHEET)

    # Chỉ cho chạy một cửa sổ: lần chạy sau gửi tín hiệu để đưa cửa sổ cũ lên trước rồi thoát
    server = _single_instance()
    if server is None:
        print("Ứng dụng đang chạy - đưa cửa sổ hiện có lên trước.")
        sys.exit(0)

    cfg = AppConfig.load()
    win = MainWindow(cfg, initial_source=args.source)

    def _raise_window():
        while server.hasPendingConnections():
            server.nextPendingConnection().close()
        if win.isMinimized():
            win.showNormal()
        win.raise_()
        win.activateWindow()

    server.newConnection.connect(_raise_window)
    win.show()
    if args.source:
        win.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
