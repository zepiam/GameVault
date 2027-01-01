"""
GameVault - Steam-style Local Game Library & Launcher
Features:
- Drive & Folder scanner for game executables (with generic engine filtering)
- Automatic game name detection & cleanup
- Online cover fetching from Steam CDN (600x900)
- Custom cover image uploading
- Zoom / Card size slider for thumbnail customization
- Detailed Game View with Steam description & screenshots
- Search cover by keyword or paste Steam Store Link / AppID
- One-click Game Play launcher
"""

import sys
import os
import re
import subprocess
import time
import webbrowser
import urllib.parse
from pathlib import Path
from typing import Optional, List, Dict, Tuple

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize, QPoint, QUrl
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QLocalServer, QLocalSocket
from PyQt6.QtGui import QIcon, QPixmap, QImage, QPainter, QColor, QFont, QAction, QCursor, QFontDatabase, QPen, QPainterPath
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QLineEdit, QComboBox, QFileDialog,
    QProgressBar, QScrollArea, QGridLayout, QFrame, QDialog,
    QMessageBox, QMenu, QSizePolicy, QToolButton, QSlider, QTextEdit,
    QColorDialog, QListWidget, QListWidgetItem, QCheckBox, QSystemTrayIcon,
    QStackedWidget, QFileIconProvider, QRadioButton, QButtonGroup,
    QProxyStyle, QStyle, QWidgetAction, QSpinBox
)

import winreg
import scanner
import cover_fetcher
import google_play
from db import LibraryDB
import updater

REG_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_REG_NAME = "GameVault"

def set_windows_autostart(enable: bool) -> bool:
    """Configures GameVault to launch automatically on Windows login (minimized to system tray)."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, winreg.KEY_ALL_ACCESS)
        if enable:
            exe_candidate = str(get_app_dir() / "GameVault.exe")
            if getattr(sys, 'frozen', False):
                exe_path = sys.executable
                cmd = f'"{exe_path}" --minimized'
            elif os.path.exists(exe_candidate):
                cmd = f'"{exe_candidate}" --minimized'
            else:
                main_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
                cmd = f'"{sys.executable}" "{main_py}" --minimized'
            winreg.SetValueEx(key, APP_REG_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, APP_REG_NAME)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        return True
    except Exception as e:
        print(f"[Autostart] Error configuring registry: {e}")
        return False

def is_windows_autostart_enabled() -> bool:
    """Checks if GameVault is currently registered in Windows Run registry key."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0, winreg.KEY_READ)
        val, _ = winreg.QueryValueEx(key, APP_REG_NAME)
        winreg.CloseKey(key)
        return bool(val)
    except Exception:
        return False

# Theme Palette (Steam Modern Dark)
BG_MAIN = "#0e141b"
BG_PANEL = "#161f2c"
BG_INPUT = "#161f2c"
BG_CARD = "#1e293b"
BG_CARD_HOVER = "#27364b"
BORDER_DEFAULT = "#2a3a4e"
BORDER_HOVER = "#38bdf8"
ACCENT_BLUE = "#38bdf8"
ACCENT_GREEN = "#22c55e"
ACCENT_GREEN_HOVER = "#16a34a"
TEXT_PRIMARY = "#f8fafc"
TEXT_MUTED = "#94a3b8"

# Default neutral color palette for border categories (user can rename & add freely)
DEFAULT_BORDER_CATEGORIES = [
    {"color": "#ef4444", "name": "สีแดง"},
    {"color": "#38bdf8", "name": "สีฟ้า"},
    {"color": "#a855f7", "name": "สีม่วง"},
    {"color": "#22c55e", "name": "สีเขียว"},
    {"color": "#eab308", "name": "สีเหลือง"},
    {"color": "#f97316", "name": "สีส้ม"},
    {"color": "#ec4899", "name": "สีชมพู"},
]


def get_app_dir() -> Path:
    """Returns the persistent directory where games.json and covers/ reside."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_asset_path(filename: str) -> str:
    """Returns the path to bundled assets (supporting PyInstaller _MEIPASS)."""
    if hasattr(sys, '_MEIPASS'):
        p = os.path.join(sys._MEIPASS, filename)
        if os.path.exists(p):
            return p
    return str(get_app_dir() / filename)


_ICON_CACHE: Dict[str, Tuple[int, QPixmap]] = {}
_ICON_PROVIDER: Optional[QFileIconProvider] = None

def get_executable_icon(target_path: str, lnk_path: str = "", target_size: int = 128) -> QPixmap:
    """
    Extracts high-resolution native icon from Windows executable or shortcut (.lnk).
    Caches only the most recent size per executable (icon size follows card width).
    """
    global _ICON_PROVIDER
    cache_key = f"{target_path}|{lnk_path}"
    entry = _ICON_CACHE.get(cache_key)
    if entry and entry[0] == target_size:
        return entry[1]

    if _ICON_PROVIDER is None:
        _ICON_PROVIDER = QFileIconProvider()

    path_to_inspect = target_path
    if lnk_path and os.path.exists(lnk_path):
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            sc = shell.CreateShortcut(lnk_path)
            if sc.IconLocation:
                icon_loc = sc.IconLocation.split(",")[0].strip()
                if os.path.exists(icon_loc):
                    path_to_inspect = icon_loc
            elif sc.TargetPath and os.path.exists(sc.TargetPath):
                path_to_inspect = sc.TargetPath
        except Exception:
            pass
        if not path_to_inspect or not os.path.exists(path_to_inspect):
            path_to_inspect = lnk_path

    pix = QPixmap()
    if path_to_inspect and os.path.exists(path_to_inspect):
        try:
            qicon = _ICON_PROVIDER.icon(QtCore.QFileInfo(path_to_inspect))
            raw_pix = qicon.pixmap(256, 256)
            if not raw_pix.isNull():
                pix = raw_pix.scaled(
                    target_size, target_size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                )
        except Exception as e:
            print(f"[IconExtract] Error extracting icon for {path_to_inspect}: {e}")

    _ICON_CACHE[cache_key] = (target_size, pix)
    return pix


_PLATFORM_ICON_CACHE: Dict[str, QIcon] = {}
_PLATFORM_PIXMAP_CACHE: Dict[str, QPixmap] = {}

def get_platform_icon(platform: str) -> QIcon:
    """Returns a cached QIcon for the given platform (steam, epic, gog, ubisoft, ea, bluestacks/android)."""
    p_key = "android" if platform.lower() == "bluestacks" else platform.lower()
    if p_key in _PLATFORM_ICON_CACHE:
        return _PLATFORM_ICON_CACHE[p_key]

    icon_path = get_asset_path(os.path.join("assets", "icons", f"{p_key}.png"))
    if os.path.exists(icon_path):
        icon = QIcon(icon_path)
    else:
        icon = QIcon()
    _PLATFORM_ICON_CACHE[p_key] = icon
    return icon

def get_platform_pixmap(platform: str, width: int = 16, height: int = 16) -> QPixmap:
    """Returns a scaled QPixmap for UI labels/headers for the given platform."""
    p_key = "android" if platform.lower() == "bluestacks" else platform.lower()
    cache_key = f"{p_key}_{width}x{height}"
    if cache_key in _PLATFORM_PIXMAP_CACHE:
        return _PLATFORM_PIXMAP_CACHE[cache_key]

    icon_path = get_asset_path(os.path.join("assets", "icons", f"{p_key}.png"))
    if os.path.exists(icon_path):
        pix = QPixmap(icon_path).scaled(
            width, height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
    else:
        pix = QPixmap()
    _PLATFORM_PIXMAP_CACHE[cache_key] = pix
    return pix


# Memory model (v1.3.9):
# - _COVER_CACHE keeps exactly ONE scaled pixmap per cover+mode (the size currently on screen).
#   Card width follows the window width, so keying by size used to grow without bound on every resize.
# - _RAW_COVER_CACHE holds decoded originals only while the user is actively resizing; it is
#   released automatically after RAW_CACHE_IDLE_MS of no cover requests.
_COVER_CACHE: Dict[str, Tuple[int, int, QPixmap]] = {}
_RAW_COVER_CACHE: Dict[str, QImage] = {}
RAW_CACHE_IDLE_MS = 3000
_RAW_RELEASE_TIMER: Optional[QtCore.QTimer] = None


def _schedule_raw_cache_release():
    """(Re)starts a single-shot timer that drops decoded originals once resizing settles."""
    global _RAW_RELEASE_TIMER
    if QApplication.instance() is None:
        return
    if _RAW_RELEASE_TIMER is None:
        _RAW_RELEASE_TIMER = QtCore.QTimer()
        _RAW_RELEASE_TIMER.setSingleShot(True)
        _RAW_RELEASE_TIMER.timeout.connect(_RAW_COVER_CACHE.clear)
    _RAW_RELEASE_TIMER.start(RAW_CACHE_IDLE_MS)


def get_cached_cover_pixmap(cover_path: str, poster_width: int, poster_height: int, is_grayscale: bool = False) -> Optional[QPixmap]:
    """Returns the cover scaled to the given poster size, caching only the current size per cover."""
    if not cover_path or not os.path.exists(cover_path):
        return None
    mode_tag = "gray" if is_grayscale else "color"
    cache_key = f"{cover_path}|{mode_tag}"
    entry = _COVER_CACHE.get(cache_key)
    if entry and entry[0] == poster_width and entry[1] == poster_height:
        return entry[2]

    try:
        raw_pix = _RAW_COVER_CACHE.get(cover_path)
        if raw_pix is None or raw_pix.isNull():
            raw_pix = QImage(cover_path)
            if raw_pix.isNull():
                return None
            _RAW_COVER_CACHE[cover_path] = raw_pix
        _schedule_raw_cache_release()

        scaled = raw_pix.scaled(
            poster_width, poster_height,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation
        )
        cropped = scaled.copy(0, 0, poster_width, poster_height)
        if is_grayscale:
            cropped = cropped.convertToFormat(QImage.Format.Format_Grayscale8)
        res_pix = QPixmap.fromImage(cropped)
        _COVER_CACHE[cache_key] = (poster_width, poster_height, res_pix)
        return res_pix
    except Exception as e:
        print(f"[CoverCache] Error loading {cover_path}: {e}")
        return None

def exec_dialog(dlg: QDialog) -> int:
    """Runs a modal dialog, then schedules its deletion.

    Dialogs created with a parent are owned by Qt; dropping the Python reference does NOT
    free them, so every opened dialog (with its posters/screenshots) used to stay in RAM.
    deleteLater() runs only once control returns to this event-loop level, so callers can
    still read attributes such as dlg.selected_exe right after this returns."""
    result = dlg.exec()
    dlg.deleteLater()
    return result


def trim_process_memory():
    """Returns unused memory to Windows (used while the app sits in the System Tray)."""
    import gc
    gc.collect()
    _RAW_COVER_CACHE.clear()
    _ICON_CACHE.clear()
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
        k32.SetProcessWorkingSetSize(k32.GetCurrentProcess(), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
    except Exception as e:
        print(f"[Memory] Working set trim failed: {e}")


def clear_cover_cache(cover_path: Optional[str] = None):
    """Invalidates cached cover pixmaps when a cover is downloaded or updated."""
    global _COVER_CACHE, _RAW_COVER_CACHE, _TRAY_THUMB_CACHE
    if cover_path:
        _RAW_COVER_CACHE.pop(cover_path, None)
        keys_to_del = [k for k in _COVER_CACHE if k.startswith(f"{cover_path}|")]
        for k in keys_to_del:
            _COVER_CACHE.pop(k, None)
        _TRAY_THUMB_CACHE.pop(cover_path, None)
    else:
        _COVER_CACHE.clear()
        _RAW_COVER_CACHE.clear()
        _TRAY_THUMB_CACHE.clear()


class TrayMenuStyle(QProxyStyle):
    """Custom style for system tray context menu supporting 4:3 (40x30) cover thumbnails."""
    def pixelMetric(self, metric, option=None, widget=None):
        if metric == QStyle.PixelMetric.PM_SmallIconSize:
            return 40
        return super().pixelMetric(metric, option, widget)


_TRAY_THUMB_CACHE: Dict[str, QPixmap] = {}
_TRAY_PLACEHOLDER_THUMB: Optional[QPixmap] = None

def get_tray_cover_thumbnail(cover_path: Optional[str] = None, width: int = 40, height: int = 30) -> QPixmap:
    """
    Creates or returns a cached 4:3 (40x30) thumbnail for the tray context menu.
    If cover_path exists, renders smooth-scaled rounded cover art.
    If no cover exists, renders a sleek rounded frame with '?' in the center.
    """
    global _TRAY_PLACEHOLDER_THUMB, _TRAY_THUMB_CACHE

    if cover_path and os.path.exists(cover_path):
        if cover_path in _TRAY_THUMB_CACHE:
            return _TRAY_THUMB_CACHE[cover_path]

        try:
            src = QPixmap(cover_path)
            if not src.isNull():
                scaled = src.scaled(
                    width, height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation
                )
                crop_x = max(0, (scaled.width() - width) // 2)
                crop_y = max(0, (scaled.height() - height) // 2)
                cropped = scaled.copy(crop_x, crop_y, width, height)

                res = QPixmap(width, height)
                res.fill(Qt.GlobalColor.transparent)
                p = QPainter(res)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

                path = QPainterPath()
                path.addRoundedRect(0.5, 0.5, width - 1, height - 1, 4, 4)
                p.setClipPath(path)
                p.drawPixmap(0, 0, cropped)

                # Subtle 1px inner border
                p.setClipping(False)
                p.setPen(QPen(QColor(255, 255, 255, 40), 1))
                p.drawPath(path)
                p.end()

                _TRAY_THUMB_CACHE[cover_path] = res
                return res
        except Exception as e:
            print(f"[TrayThumb] Error loading {cover_path}: {e}")

    # Fallback placeholder (frame with '?')
    if _TRAY_PLACEHOLDER_THUMB is not None:
        return _TRAY_PLACEHOLDER_THUMB

    placeholder = QPixmap(width, height)
    placeholder.fill(Qt.GlobalColor.transparent)
    p = QPainter(placeholder)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    path = QPainterPath()
    path.addRoundedRect(0.5, 0.5, width - 1, height - 1, 4, 4)
    p.fillPath(path, QColor("#1e293b"))
    p.setPen(QPen(QColor("#475569"), 1))
    p.drawPath(path)

    p.setPen(QColor("#94a3b8"))
    font = QFont("Segoe UI Variable", 12, QFont.Weight.Bold)
    p.setFont(font)
    p.drawText(0, 0, width, height, Qt.AlignmentFlag.AlignCenter, "?")
    p.end()

    _TRAY_PLACEHOLDER_THUMB = placeholder
    return _TRAY_PLACEHOLDER_THUMB


class TrayHeaderWidget(QWidget):
    """Header item for System Tray context menu with centered text, dark background, and underline."""
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(0)

        # Header bar with darker background
        top_bar = QWidget()
        top_bar.setStyleSheet("background-color: #080c14; border-radius: 6px 6px 0 0;")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(8, 7, 8, 7)

        lbl = QLabel(title)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-weight: bold; letter-spacing: 0.5px;")
        top_layout.addWidget(lbl)
        layout.addWidget(top_bar)

        # Hairline divider
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("background-color: #1e293b; max-height: 1px; border: none;")
        layout.addWidget(sep)


class TrayRecentGameWidget(QWidget):
    """Compact recent game item for System Tray with 4:3 cover thumbnail, right padding, and hover effect."""
    def __init__(self, cover_pixmap: QPixmap, title: str, action: QWidgetAction, on_click=None, parent=None):
        super().__init__(parent)
        self.action = action
        self.on_click = on_click
        self._hovered = False
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(12)  # Generous padding between cover and title

        # 4:3 Cover thumbnail (40x30)
        img_lbl = QLabel()
        img_lbl.setFixedSize(40, 30)
        img_lbl.setPixmap(cover_pixmap)
        img_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(img_lbl)

        # Game title
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("color: #f1f5f9; font-size: 13px; font-weight: 500;")
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.title_lbl, 1)

        self._update_style()

    def _update_style(self):
        if self._hovered:
            self.setStyleSheet("TrayRecentGameWidget { background-color: #1e293b; border-radius: 5px; }")
            self.title_lbl.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 600;")
        else:
            self.setStyleSheet("TrayRecentGameWidget { background-color: transparent; border-radius: 5px; }")
            self.title_lbl.setStyleSheet("color: #f1f5f9; font-size: 13px; font-weight: 500;")

    def enterEvent(self, event):
        self._hovered = True
        self._update_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._update_style()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # Find parent QMenu and close
            p = self.parent()
            while p and not isinstance(p, QMenu):
                p = p.parent()
            if p:
                p.close()
            if self.action:
                self.action.trigger()
            elif self.on_click:
                self.on_click()
        super().mouseReleaseEvent(event)


class TrayTwoColumnRecentWidget(QWidget):
    """
    Two-column Recent Games layout widget for System Tray QMenu:
    - Left Column: Games/Software in GameVault (Local, Non-Steam, Custom executables/scripts)
    - Center Vertical Divider
    - Right Column: Games from Steam Library
    """
    def __init__(self, gv_items: List[Dict], steam_items: List[Dict], on_launch_callback=None, parent_menu=None):
        super().__init__(parent_menu)
        self.on_launch = on_launch_callback
        self.parent_menu = parent_menu

        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(6, 4, 6, 4)
        main_layout.setSpacing(8)

        # Left Column: GameVault items
        col_gv = self._build_column(
            title="GameVault Library",
            count_str=f"{len(gv_items)}",
            items=gv_items,
            icon_kind="folder"
        )
        main_layout.addWidget(col_gv, 1)

        # Center Vertical Divider
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setStyleSheet("background-color: #1e293b; max-width: 1px; min-width: 1px; border: none;")
        main_layout.addWidget(sep)

        # Right Column: Steam items
        col_steam = self._build_column(
            title="Steam Library",
            count_str=f"{len(steam_items)}",
            items=steam_items,
            icon_kind="steam"
        )
        main_layout.addWidget(col_steam, 1)

    def _build_column(self, title: str, count_str: str, items: List[Dict], icon_kind: str = "folder") -> QWidget:
        container = QWidget()
        container.setMinimumWidth(230)
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        # Column Header bar
        hdr = QWidget()
        hdr.setStyleSheet("background-color: #080c14; border-radius: 5px; border: 1px solid #1e293b;")
        hdr_lay = QHBoxLayout(hdr)
        hdr_lay.setContentsMargins(8, 6, 8, 6)
        hdr_lay.setSpacing(6)

        if icon_kind == "steam":
            pix = get_platform_pixmap("steam", 16, 16)
            if not pix.isNull():
                lbl_icon = QLabel()
                lbl_icon.setPixmap(pix)
                lbl_icon.setFixedSize(16, 16)
                lbl_icon.setScaledContents(True)
                hdr_lay.addWidget(lbl_icon)
        elif icon_kind == "folder":
            lbl_icon = QLabel("📁")
            lbl_icon.setStyleSheet("font-size: 13px;")
            hdr_lay.addWidget(lbl_icon)

        lbl_title = QLabel(title)
        lbl_title.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: bold;")
        hdr_lay.addWidget(lbl_title)

        lbl_sub = QLabel(f"({count_str})")
        lbl_sub.setStyleSheet("color: #64748b; font-size: 11px;")
        hdr_lay.addWidget(lbl_sub)
        hdr_lay.addStretch()

        lay.addWidget(hdr)

        if not items:
            empty_lbl = QLabel("ไม่มีรายการล่าสุด")
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setStyleSheet("color: #64748b; font-size: 11.5px; padding: 22px 0; font-style: italic;")
            lay.addWidget(empty_lbl)
        else:
            for g in items:
                row = self._build_item_row(g)
                lay.addWidget(row)

        lay.addStretch()
        return container

    def _build_item_row(self, game: Dict) -> QWidget:
        row = QWidget()
        row.setFixedHeight(34)
        row.setCursor(Qt.CursorShape.PointingHandCursor)
        row.setAttribute(Qt.WidgetAttribute.WA_Hover)

        lay = QHBoxLayout(row)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(10)

        # 4:3 Cover thumbnail (40x30)
        cover_p = game.get("cover_path")
        thumb_pix = get_tray_cover_thumbnail(cover_p, width=40, height=30)
        img_lbl = QLabel()
        img_lbl.setFixedSize(40, 30)
        img_lbl.setPixmap(thumb_pix)
        img_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(img_lbl)

        # Game title
        name = game.get("name", "Unknown")
        disp_name = (name[:20] + "..") if len(name) > 22 else name
        title_lbl = QLabel(disp_name)
        title_lbl.setStyleSheet("color: #f1f5f9; font-size: 12.5px; font-weight: 500;")
        title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(title_lbl, 1)

        def enterEvent(event):
            row.setStyleSheet("background-color: #1e293b; border-radius: 4px;")
            title_lbl.setStyleSheet("color: #38bdf8; font-size: 12.5px; font-weight: 600;")
        def leaveEvent(event):
            row.setStyleSheet("background-color: transparent; border-radius: 4px;")
            title_lbl.setStyleSheet("color: #f1f5f9; font-size: 12.5px; font-weight: 500;")
        def mouseReleaseEvent(event):
            if event.button() == Qt.MouseButton.LeftButton:
                if self.parent_menu:
                    self.parent_menu.close()
                else:
                    p = self.parent()
                    while p and not isinstance(p, QMenu):
                        p = p.parent()
                    if p:
                        p.close()
                if self.on_launch:
                    self.on_launch(game)

        row.enterEvent = enterEvent
        row.leaveEvent = leaveEvent
        row.mouseReleaseEvent = mouseReleaseEvent
        return row


def get_game_platform(game: Dict) -> str:
    """
    Detects the gaming platform / source of a game based on paths, executable, and shortcut.
    Returns: 'software', 'steam', 'epic', 'ubisoft', 'gog', 'ea', 'bluestacks', 'googleplay', or 'local'.
    Manual override in game['platform'] takes absolute priority!
    """
    if game.get("is_software") or game.get("item_type") == "software":
        return "software"

    override = game.get("platform") or game.get("platform_override")
    if override and override.lower() in ("software", "steam", "epic", "ubisoft", "gog", "ea", "bluestacks", "googleplay", "local"):
        return override.lower()

    folder = (game.get("folder_path") or "").lower()
    exe = (game.get("exe_path") or "").lower()
    lnk = (game.get("lnk_path") or "").lower()
    args = (game.get("launch_args") or "").lower()

    # 0. Google Play Games (exe_path is a googleplaygames:// launch link)
    if google_play.is_google_play_game(game):
        return "googleplay"

    # 1. Android / BlueStacks shortcuts or players (MUST specifically contain bluestacks or hd-player)
    # Generic Windows desktop shortcuts (.lnk) are NOT treated as BlueStacks!
    if "bluestacks" in exe or "hd-player" in exe or "bluestacks" in folder or "bluestacks" in lnk or "hd-player" in lnk or "bluestacks" in args:
        return "bluestacks"

    norm_path = f"{folder} {exe} {lnk}".replace("/", "\\")

    # 2. Steam Library
    if "steamlibrary" in norm_path or "steamapps" in norm_path or "\\steam\\" in norm_path or game.get("source") == "steam" or (game.get("appid") and not game.get("exe_path")):
        return "steam"

    # 3. Epic Games Store
    if "\\epic games\\" in norm_path or "\\epicgames\\" in norm_path or "\\epic games" in folder or "/epic games" in folder:
        return "epic"

    # 4. Ubisoft Connect / Uplay
    if "\\ubisoft" in norm_path or "\\uplay" in norm_path or "ubisoft game launcher" in norm_path:
        return "ubisoft"

    # 5. GOG Galaxy
    if "\\gog games\\" in norm_path or "\\gog galaxy\\" in norm_path or "\\gog.com\\" in norm_path or folder.endswith("\\gog games") or "/gog games" in folder:
        return "gog"

    # 6. EA App / Origin
    if "\\ea games\\" in norm_path or "\\origin games\\" in norm_path or "\\ea\\" in norm_path or "\\origin\\" in norm_path:
        return "ea"

    return "local"


def is_steam_game(game: Dict) -> bool:
    """Backward compatibility helper."""
    return get_game_platform(game) == "steam"


DEMO_PATTERNS = [
    r'\bdemo\b',
    r'\bplaytest\b',
    r'\bplay test\b',
    r'\bclosed beta\b',
    r'\bopen beta\b',
    r'\bbeta test\b',
    r'\bbeta\b',
    r'\bfree trial\b',
    r'\btrial version\b',
    r'\(demo\)',
    r'\[demo\]',
    r'- demo',
    r': demo',
    r'\bprologue\b',
    r'\bdedicated server\b',
    r'\btest server\b',
    r'\btesting grounds\b',
]

def is_game_demo_or_playtest(game: Dict) -> bool:
    """Returns True if the game is identified as a demo, playtest, beta, or dedicated server."""
    if game.get("item_type") == "demo" or game.get("is_demo"):
        return True
    name = (game.get("name") or "").lower()
    for p in DEMO_PATTERNS:
        if re.search(p, name, re.IGNORECASE):
            return True
    return False


PLATFORM_META = {
    "software": {
        "label": "SOFTWARE",
        "bg": "#1e1b4b",
        "border": "#4338ca",
        "text": "#818cf8",
        "glow": "#6366f1",
        "tab_name": "Software",
        "tip": "โปรแกรมและซอฟต์แวร์ (Application / Tool)"
    },
    "steam": {
        "label": "STEAM",
        "bg": "#0c2738",
        "border": "#1e608f",
        "text": "#38bdf8",
        "glow": "#1e5a84",
        "tab_name": "Steam",
        "tip": "เกมจาก Steam Library"
    },
    "epic": {
        "label": "EPIC",
        "bg": "#18181b",
        "border": "#3f3f46",
        "text": "#facc15",
        "glow": "#ca8a04",
        "tab_name": "Epic Games",
        "tip": "เกมจาก Epic Games Store"
    },
    "ubisoft": {
        "label": "UBISOFT",
        "bg": "#0f172a",
        "border": "#2563eb",
        "text": "#60a5fa",
        "glow": "#3b82f6",
        "tab_name": "Ubisoft",
        "tip": "เกมจาก Ubisoft Connect"
    },
    "gog": {
        "label": "GOG",
        "bg": "#2e1065",
        "border": "#7c3aed",
        "text": "#c084fc",
        "glow": "#9333ea",
        "tab_name": "GOG Galaxy",
        "tip": "เกมจาก GOG Galaxy"
    },
    "ea": {
        "label": "EA",
        "bg": "#2a0808",
        "border": "#dc2626",
        "text": "#f87171",
        "glow": "#ef4444",
        "tab_name": "EA App",
        "tip": "เกมจาก EA App / Origin"
    },
    "bluestacks": {
        "label": "ANDROID",
        "bg": "#064e3b",
        "border": "#059669",
        "text": "#34d399",
        "glow": "#10b981",
        "tab_name": "Android",
        "tip": "เกม Android (BlueStacks)"
    },
    "googleplay": {
        "label": "PLAY GAMES",
        "bg": "#052e2b",
        "border": "#0d9488",
        "text": "#5eead4",
        "glow": "#14b8a6",
        "tab_name": "Google Play Games",
        "tip": "เกมจาก Google Play Games บน PC"
    },
    "local": {
        "label": "LOCAL",
        "bg": "#1a222d",
        "border": "#2e3d4f",
        "text": "#94a3b8",
        "glow": None,
        "tab_name": "Non-Steam",
        "tip": "เกมทั่วไป (Local / Portable)"
    }
}


class ScannerThread(QThread):
    progress = pyqtSignal(str, int, int)
    finished_scan = pyqtSignal(list)

    def __init__(self, target_dir: Optional[str] = None, monitored_dirs: Optional[List[str]] = None, existing_checker=None):
        super().__init__()
        self.target_dir = target_dir
        self.monitored_dirs = monitored_dirs
        self.existing_checker = existing_checker
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        def cb(folder_name, current, total):
            self.progress.emit(folder_name, current, total)

        if self.monitored_dirs:
            results = scanner.scan_monitored_directories(
                self.monitored_dirs,
                existing_checker=self.existing_checker,
                progress_callback=cb,
                cancel_flag=lambda: self._is_cancelled
            )
        elif self.target_dir:
            results = scanner.scan_games_directory(
                self.target_dir,
                existing_checker=self.existing_checker,
                progress_callback=cb,
                cancel_flag=lambda: self._is_cancelled
            )
        self.finished_scan.emit(results)


class SteamSyncWorker(QThread):
    progress = pyqtSignal(str, int, int)
    finished_sync = pyqtSignal(dict)

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        try:
            import steam_sync
            def cb(name, curr, total):
                self.progress.emit(name, curr, total)

            res = steam_sync.sync_steam_library_into_db(
                self.db,
                progress_callback=cb,
                cancel_flag=lambda: self._is_cancelled
            )
            self.finished_sync.emit(res)
        except Exception as e:
            self.finished_sync.emit({"status": "error", "message": str(e)})


class CoverFetchWorker(QThread):
    cover_downloaded = pyqtSignal(str, str, dict)  # game_id, cover_path, details_dict

    def __init__(self, games_to_fetch: List[Dict]):
        super().__init__()
        self.games_to_fetch = games_to_fetch
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        for game in self.games_to_fetch:
            if self._is_cancelled:
                break
            cover_path = game.get("cover_path")
            if cover_path and not os.path.exists(cover_path):
                # Play Games: its own cached art is always the right game; a Steam name search may not be
                package = google_play.get_package(game.get("exe_path"))
                if package and google_play.create_cover(package, cover_path):
                    self.cover_downloaded.emit(game["id"], cover_path, {})
                    continue
                details = cover_fetcher.fetch_cover_for_game(game["name"], cover_path)
                if details and os.path.exists(cover_path):
                    self.cover_downloaded.emit(game["id"], cover_path, details)
                time.sleep(0.2)


class ScreenshotViewerDialog(QDialog):
    """Full-size screenshot popup viewer."""
    def __init__(self, image_url_or_path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Screenshot Preview")
        self.resize(960, 560)
        self.setStyleSheet(f"background-color: {BG_MAIN};")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)

        self.img_label = QLabel("Loading image...")
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_label.setStyleSheet(f"color: {TEXT_MUTED};")
        layout.addWidget(self.img_label)

        # Load local or remote image
        if os.path.exists(image_url_or_path):
            pix = QPixmap(image_url_or_path)
            self.display_pixmap(pix)
        else:
            # Load from web in background or simple download
            local_cache = str(get_app_dir() / "covers" / f"temp_view_{int(time.time()*1000)}.jpg")
            if cover_fetcher.download_file_to(image_url_or_path, local_cache):
                pix = QPixmap(local_cache)
                self.display_pixmap(pix)
                try:
                    os.remove(local_cache)
                except OSError:
                    pass
            else:
                self.img_label.setText("Failed to load full screenshot.")

    def display_pixmap(self, pix: QPixmap):
        if not pix.isNull():
            scaled = pix.scaled(
                self.width() - 30, self.height() - 30,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            self.img_label.setPixmap(scaled)
            self.img_label.setText("")


class CoverResultCard(QFrame):
    """
    Visual Card in Search Results showing the actual Steam Cover Art,
    Title, AppID, and selection button.
    """
    chosen = pyqtSignal(dict)

    def __init__(self, item: Dict, net_manager: QNetworkAccessManager, parent=None):
        super().__init__(parent)
        self.item = item
        self.net_manager = net_manager
        self.setFixedSize(235, 420)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QFrame {{
                background-color: {BG_PANEL};
                border: 2px solid {BORDER_DEFAULT};
                border-radius: 8px;
            }}
            QFrame:hover {{
                border-color: {BORDER_HOVER};
                background-color: {BG_CARD};
            }}
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        # Image Container (2:3 Aspect Ratio)
        self.img_label = QLabel("⏳ Loading Cover...")
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_label.setFixedSize(219, 305)
        self.img_label.setStyleSheet(f"""
            background-color: #101721;
            color: {TEXT_MUTED};
            border-radius: 6px;
            font-size: 11px;
            font-weight: bold;
        """)
        lay.addWidget(self.img_label)

        # Game Title
        title = QLabel(item['name'])
        title.setStyleSheet(f"font-weight: bold; font-size: 13px; color: {TEXT_PRIMARY};")
        metrics = title.fontMetrics()
        elided = metrics.elidedText(item['name'], Qt.TextElideMode.ElideRight, 215)
        title.setText(elided)
        title.setToolTip(item['name'])
        lay.addWidget(title)

        # Source & Info Badge
        source_badge = QLabel()
        if item.get('source') == 'steamgriddb':
            source_badge.setText("🎨 SteamGridDB (Custom)")
            source_badge.setStyleSheet(f"""
                background-color: #0c2d48;
                color: {ACCENT_BLUE};
                border: 1px solid #1e4976;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11px;
                font-weight: bold;
            """)
        else:
            appid_str = f"AppID: {item['appid']}" if item.get('appid') else ""
            source_badge.setText(f"🎮 Steam Official  {appid_str}".strip())
            source_badge.setStyleSheet(f"""
                background-color: #052e16;
                color: {ACCENT_GREEN};
                border: 1px solid #166534;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11px;
                font-weight: bold;
            """)
        lay.addWidget(source_badge)

        # Select Button
        btn = QPushButton("✔ Use This Cover")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {ACCENT_GREEN};
                color: white;
                font-weight: bold;
                border-radius: 4px;
                padding: 6px 12px;
                font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {ACCENT_GREEN_HOVER}; }}
        """)
        btn.clicked.connect(lambda: self.chosen.emit(self.item))
        lay.addWidget(btn)

        # Asynchronously fetch image
        self.load_image(item['poster_url'], fallback_url=item.get('header_url'))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(self.item)

    def load_image(self, url: str, fallback_url: Optional[str] = None):
        if not url:
            self.img_label.setText("No Image")
            return
        req = QNetworkRequest(QUrl(url))
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, True)
        reply = self.net_manager.get(req)
        reply.finished.connect(lambda: self.on_image_finished(reply, fallback_url))

    def on_image_finished(self, reply, fallback_url):
        data = reply.readAll().data()
        reply.deleteLater()
        pix = QPixmap()
        if data and pix.loadFromData(data) and not pix.isNull():
            scaled = pix.scaled(
                219, 305,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
            cropped = scaled.copy(0, 0, 219, 305)
            self.img_label.setPixmap(cropped)
            self.img_label.setText("")
        elif fallback_url:
            self.load_image(fallback_url, fallback_url=None)
        else:
            self.img_label.setText("No Cover Found")


class SettingsDialog(QDialog):
    """
    Modern Settings Dialog for GameVault.
    Cardless, clean layout designed with Noto Sans Thai typography.
    """
    def __init__(self, db: LibraryDB, parent=None):
        super().__init__(parent)
        self.db = db
        self.main_window = parent if isinstance(parent, QMainWindow) else None
        self._initial_theme = self.db.get_setting("theme_mode", "dark") if self.db else "dark"
        self._initial_bg_path = self.db.get_setting("bg_image_path", "") if self.db else ""
        self._initial_opacity = self.db.get_setting("bg_opacity", 30) if self.db else 30
        self.setWindowTitle("Setting - GameVault")
        self.resize(920, 750)
        self.setMinimumSize(860, 660)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {BG_MAIN};
                color: {TEXT_PRIMARY};
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QLabel {{
                color: {TEXT_PRIMARY};
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QLineEdit {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 10px 14px;
                color: {TEXT_PRIMARY};
                font-size: 13.5px;
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QLineEdit:focus {{
                border-color: {ACCENT_BLUE};
            }}
            QListWidget {{
                background-color: #0b1118;
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 6px;
                color: {TEXT_PRIMARY};
                font-size: 13px;
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QListWidget::item {{
                padding: 8px 12px;
                border-radius: 4px;
                border-bottom: 1px solid #1e293b;
            }}
            QListWidget::item:selected {{
                background-color: #1e3a5f;
                color: #38bdf8;
                font-weight: bold;
            }}
            QCheckBox {{
                color: {TEXT_PRIMARY};
                font-size: 13.5px;
                font-weight: 600;
                spacing: 10px;
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QCheckBox::indicator {{
                width: 19px;
                height: 19px;
                border-radius: 4px;
                border: 1px solid #475569;
                background-color: #1e293b;
            }}
            QCheckBox::indicator:checked {{
                background-color: {ACCENT_BLUE};
                border-color: {ACCENT_BLUE};
            }}
            QRadioButton {{
                color: {TEXT_PRIMARY};
                font-size: 13.5px;
                font-weight: 600;
                spacing: 8px;
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QRadioButton::indicator {{
                width: 17px;
                height: 17px;
                border-radius: 9px;
                border: 1px solid #475569;
                background-color: #1e293b;
            }}
            QRadioButton::indicator:checked {{
                background-color: {ACCENT_BLUE};
                border-color: {ACCENT_BLUE};
            }}
            QPushButton {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                color: {TEXT_PRIMARY};
                font-weight: 600;
                border-radius: 6px;
                padding: 8px 16px;
                font-size: 13px;
                font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
            }}
            QPushButton:hover {{
                background-color: {BG_CARD};
                border-color: {BORDER_HOVER};
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 0px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(255, 255, 255, 0.15);
                min-height: 24px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {ACCENT_BLUE};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                background: none;
                border: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
        """)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(24, 20, 24, 20)
        main_layout.setSpacing(16)

        # ---------------- Top Header ----------------
        header_row = QHBoxLayout()
        header_row.setSpacing(12)

        h_title_box = QVBoxLayout()
        h_title_box.setSpacing(4)
        h_title = QLabel("⚙️ Setting")
        h_title.setStyleSheet("font-size: 20px; font-weight: bold; color: #f8fafc;")
        h_sub = QLabel("ปรับแต่งโฟลเดอร์คลังเกม, ระบบเริ่มต้นอัตโนมัติ, การแสดงผล Software และการเชื่อมต่อ SteamGridDB")
        h_sub.setStyleSheet("font-size: 13px; color: #94a3b8;")
        h_title_box.addWidget(h_title)
        h_title_box.addWidget(h_sub)
        header_row.addLayout(h_title_box)
        header_row.addStretch()
        main_layout.addLayout(header_row)

        # Top separator
        top_sep = QFrame()
        top_sep.setFrameShape(QFrame.Shape.HLine)
        top_sep.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        main_layout.addWidget(top_sep)

        # ---------------- Body (Sidebar + Content Pages) ----------------
        body_layout = QHBoxLayout()
        body_layout.setSpacing(20)

        # Left Sidebar (Nav) - Clean, borderless sidebar
        nav_widget = QWidget()
        nav_widget.setFixedWidth(200)
        nav_layout = QVBoxLayout(nav_widget)
        nav_layout.setContentsMargins(0, 4, 12, 4)
        nav_layout.setSpacing(6)

        self.nav_btns = []
        nav_items = [
            ("📁 โฟลเดอร์คลังเกม", "Monitored Folders"),
            ("⚙️ ทั่วไป", "General"),
            ("💻 ตั้งค่าคลัง", "Library Setting"),
            ("🎨 เชื่อมต่อ SteamGridDB", "Integration"),
            ("🚀 อัพเดท", "Update"),
        ]

        for idx, (title_th, sub_en) in enumerate(nav_items):
            btn = QPushButton(f"{title_th}\n{sub_en}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(self._nav_btn_style(idx == 0))
            btn.clicked.connect(lambda _, i=idx: self.switch_page(i))
            nav_layout.addWidget(btn)
            self.nav_btns.append(btn)

        nav_layout.addStretch()
        body_layout.addWidget(nav_widget)

        # Vertical Divider between sidebar and content
        v_sep = QFrame()
        v_sep.setFrameShape(QFrame.Shape.VLine)
        v_sep.setStyleSheet("background-color: #1e293b; border: none; max-width: 1px;")
        body_layout.addWidget(v_sep)

        # Right Pages Stack
        self.pages = QStackedWidget()

        # ==================== Page 0: Monitored Game Folders ====================
        page_folders = QWidget()
        pf_layout = QVBoxLayout(page_folders)
        pf_layout.setContentsMargins(8, 4, 8, 4)
        pf_layout.setSpacing(16)

        # Section Header
        sec0_head = QVBoxLayout()
        sec0_head.setSpacing(4)
        sec0_title = QLabel("โฟลเดอร์ตรวจหาเกม (Monitored Folders)")
        sec0_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #38bdf8;")
        sec0_desc = QLabel(
            "GameVault จะคอยตรวจหาเกมใหม่จากโฟลเดอร์เหล่านี้เมื่อสั่งสแกนหรือเมื่อเปิดโปรแกรม\n"
            "ระบบจะเพิ่มเฉพาะเกมใหม่เข้ามายังคลัง โดยไม่ลบหรือเปลี่ยนแปลงเกมเดิมที่คุณปรับแต่งไว้"
        )
        sec0_desc.setWordWrap(True)
        sec0_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px; line-height: 1.5;")
        sec0_head.addWidget(sec0_title)
        sec0_head.addWidget(sec0_desc)
        pf_layout.addLayout(sec0_head)

        # List Widget
        self.folder_list = QListWidget()
        self.folder_list.setFixedHeight(180)
        self.refresh_folder_list()
        pf_layout.addWidget(self.folder_list)

        # Folder Actions
        f_btn_box = QHBoxLayout()
        f_btn_box.setSpacing(10)
        add_f_btn = QPushButton("➕ เพิ่มโฟลเดอร์ (Add Folder...)")
        add_f_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_f_btn.setStyleSheet(f"background-color: #064e3b; color: #34d399; border: 1px solid #059669; font-size: 13px; padding: 7px 16px; font-weight: bold;")
        add_f_btn.clicked.connect(self.add_folder)
        f_btn_box.addWidget(add_f_btn)

        remove_f_btn = QPushButton("🗑 ลบที่เลือก (Remove)")
        remove_f_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_f_btn.setStyleSheet("background-color: #3f1d24; border: 1px solid #7f1d1d; color: #fca5a5; font-size: 13px; padding: 7px 16px;")
        remove_f_btn.clicked.connect(self.remove_folder)
        f_btn_box.addWidget(remove_f_btn)
        f_btn_box.addStretch()
        pf_layout.addLayout(f_btn_box)

        # Hairline divider
        sep0 = QFrame()
        sep0.setFrameShape(QFrame.Shape.HLine)
        sep0.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pf_layout.addWidget(sep0)

        # Option: Auto-scan on startup
        opt0_box = QVBoxLayout()
        opt0_box.setSpacing(4)
        self.auto_scan_cb = QCheckBox("ตรวจหาเกมใหม่อัตโนมัติเมื่อเปิดโปรแกรม (Auto-check on Startup)")
        auto_scan_val = self.db.get_setting("auto_scan_on_startup", True) if self.db else True
        self.auto_scan_cb.setChecked(auto_scan_val)
        opt0_box.addWidget(self.auto_scan_cb)
        opt0_sub = QLabel("ตรวจเช็คเฉพาะเกมใหม่ที่เพิ่มเข้ามาในโฟลเดอร์ที่บันทึกไว้ในเบื้องหลังอย่างเงียบๆ โดยไม่แสดงหน้าต่างกวนใจ")
        opt0_sub.setWordWrap(True)
        opt0_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 29px;")
        opt0_box.addWidget(opt0_sub)
        pf_layout.addLayout(opt0_box)

        pf_layout.addStretch()
        self.pages.addWidget(page_folders)

        # ==================== Page 1: General & System Settings ====================
        page_general = QWidget()
        pg_layout = QVBoxLayout(page_general)
        pg_layout.setContentsMargins(8, 2, 8, 2)
        pg_layout.setSpacing(10)

        # Section Header
        sec1_head = QVBoxLayout()
        sec1_head.setSpacing(2)
        sec1_title = QLabel("ทั่วไป (General)")
        sec1_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #38bdf8;")
        sec1_desc = QLabel("กำหนดพฤติกรรมการเปิดโปรแกรมและการทำงานร่วมกับ Windows System Tray")
        sec1_desc.setWordWrap(True)
        sec1_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px;")
        sec1_head.addWidget(sec1_title)
        sec1_head.addWidget(sec1_desc)
        pg_layout.addLayout(sec1_head)

        # Item 1: Windows Autostart
        item1_box = QVBoxLayout()
        item1_box.setSpacing(2)
        self.run_startup_cb = QCheckBox("เริ่มทำงานอัตโนมัติเมื่อเปิดคอมพิวเตอร์ (Run on Windows Startup)")
        startup_val = self.db.get_setting("run_on_startup", is_windows_autostart_enabled()) if self.db else True
        self.run_startup_cb.setChecked(startup_val)
        item1_box.addWidget(self.run_startup_cb)
        item1_sub = QLabel("เปิดโปรแกรมขึ้นมาทำงานอัตโนมัติใน System Tray อย่างเงียบๆ ทันทีที่เข้าสู่ระบบ Windows")
        item1_sub.setWordWrap(True)
        item1_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 29px;")
        item1_box.addWidget(item1_sub)
        pg_layout.addLayout(item1_box)

        # Hairline divider
        sep1_1 = QFrame()
        sep1_1.setFrameShape(QFrame.Shape.HLine)
        sep1_1.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pg_layout.addWidget(sep1_1)

        # Item 2: Close to Tray
        item2_box = QVBoxLayout()
        item2_box.setSpacing(2)
        self.min_tray_close_cb = QCheckBox("ย่อลง System Tray เมื่อกดปิดหน้าต่าง [X] (Minimize to Tray on Close)")
        min_tray_val = self.db.get_setting("minimize_to_tray_on_close", True) if self.db else True
        self.min_tray_close_cb.setChecked(min_tray_val)
        item2_box.addWidget(self.min_tray_close_cb)
        item2_sub = QLabel("เมื่อกดปุ่ม [X] ปิดหน้าต่าง โปรแกรมจะยังคงสแตนด์บายอยู่ในถาด Taskbar ขวาล่าง และคลิกขวาเพื่อเลือกเปิดเกมล่าสุดได้ทันที")
        item2_sub.setWordWrap(True)
        item2_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 29px;")
        item2_box.addWidget(item2_sub)
        pg_layout.addLayout(item2_box)

        # Hairline divider
        sep1_2 = QFrame()
        sep1_2.setFrameShape(QFrame.Shape.HLine)
        sep1_2.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pg_layout.addWidget(sep1_2)

        # Item 2.5: Tray Icon Theme Style
        tray_theme_box = QVBoxLayout()
        tray_theme_box.setSpacing(4)
        tray_theme_lbl = QLabel("🎮 สีไอคอน System Tray (Tray Icon Theme):")
        tray_theme_lbl.setStyleSheet("font-size: 13.5px; font-weight: bold; color: #f8fafc;")
        tray_theme_box.addWidget(tray_theme_lbl)

        tray_theme_sub = QLabel("เลือกโทนสีของไอคอนจอยเกมในถาดงาน Windows (ป้องกันไอคอนกลืนไปกับพื้นหลัง Taskbar)")
        tray_theme_sub.setWordWrap(True)
        tray_theme_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px;")
        tray_theme_box.addWidget(tray_theme_sub)

        self.tray_theme_group = QButtonGroup(self)
        tray_theme_row = QHBoxLayout()
        tray_theme_row.setSpacing(18)

        self.radio_tray_auto = QRadioButton("🔄 อัตโนมัติ (ตาม Windows)")
        self.radio_tray_white = QRadioButton("⚪ บอดี้ขาว (สำหรับจอมืด)")
        self.radio_tray_dark = QRadioButton("⚫ บอดี้ดำ (สำหรับจอขาว)")

        self.tray_theme_group.addButton(self.radio_tray_auto, 0)
        self.tray_theme_group.addButton(self.radio_tray_white, 1)
        self.tray_theme_group.addButton(self.radio_tray_dark, 2)

        saved_tray_theme = self.db.get_setting("tray_icon_theme", "auto") if self.db else "auto"
        if saved_tray_theme == "white":
            self.radio_tray_white.setChecked(True)
        elif saved_tray_theme == "dark":
            self.radio_tray_dark.setChecked(True)
        else:
            self.radio_tray_auto.setChecked(True)

        tray_theme_row.addWidget(self.radio_tray_auto)
        tray_theme_row.addWidget(self.radio_tray_white)
        tray_theme_row.addWidget(self.radio_tray_dark)
        tray_theme_row.addStretch()
        tray_theme_box.addLayout(tray_theme_row)
        pg_layout.addLayout(tray_theme_box)

        # Hairline divider
        sep1_2b = QFrame()
        sep1_2b.setFrameShape(QFrame.Shape.HLine)
        sep1_2b.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pg_layout.addWidget(sep1_2b)

        # Item 3: Platform Badges
        item3_box = QVBoxLayout()
        item3_box.setSpacing(2)
        self.show_badges_cb = QCheckBox("แสดงป้ายกำกับแพลตฟอร์มบนการ์ดเกม (Show Platform Badges)")
        show_badges_val = self.db.get_setting("show_source_badges", True) if self.db else True
        self.show_badges_cb.setChecked(show_badges_val)
        item3_box.addWidget(self.show_badges_cb)
        item3_sub = QLabel("แสดงป้ายระบุค่ายของเกม (Steam, Epic, Ubisoft, GOG, EA, Android, Local, Software) ที่มุมการ์ด")
        item3_sub.setWordWrap(True)
        item3_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 29px;")
        item3_box.addWidget(item3_sub)
        # Hairline divider
        sep1_3 = QFrame()
        sep1_3.setFrameShape(QFrame.Shape.HLine)
        sep1_3.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pg_layout.addWidget(sep1_3)

        # Item 4: ธีมและภาพพื้นหลัง (Theme & Custom Background)
        theme_sec_box = QVBoxLayout()
        theme_sec_box.setSpacing(8)

        theme_head = QLabel("🎨 ธีมและภาพพื้นหลัง (Theme & Background):")
        theme_head.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        theme_sec_box.addWidget(theme_head)

        theme_sub = QLabel(
            "เลือกโทนสีพื้นหลังหลักของโปรแกรม (ล็อคสีให้อัตโนมัติ ไม่เปลี่ยนตาม Windows) "
            "และสามารถเลือกรูปภาพเพื่อแสดงเป็นวอลเปเปอร์ด้านหลังคลังเกมได้"
        )
        theme_sub.setWordWrap(True)
        theme_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px;")
        theme_sec_box.addWidget(theme_sub)

        # Theme Mode Selector (Radio buttons)
        self.theme_group = QButtonGroup(self)
        theme_row = QHBoxLayout()
        theme_row.setSpacing(24)

        self.radio_dark = QRadioButton("🌙 โหมดมืด (Dark Mode) [แนะนำ]")
        self.radio_light = QRadioButton("☀️ โหมดขาว (Light Mode)")
        self.theme_group.addButton(self.radio_dark, 0)
        self.theme_group.addButton(self.radio_light, 1)

        saved_theme = self.db.get_setting("theme_mode", "dark") if self.db else "dark"
        if saved_theme == "light":
            self.radio_light.setChecked(True)
        else:
            self.radio_dark.setChecked(True)

        self.radio_dark.toggled.connect(self.on_theme_changed)
        self.radio_light.toggled.connect(self.on_theme_changed)

        theme_row.addWidget(self.radio_dark)
        theme_row.addWidget(self.radio_light)
        theme_row.addStretch()
        theme_sec_box.addLayout(theme_row)

        # Custom Background Image Row
        bg_img_lbl = QLabel("🖼 ภาพพื้นหลังวอลเปเปอร์ (Custom Wallpaper):")
        bg_img_lbl.setStyleSheet("font-size: 13.5px; font-weight: bold; color: #f8fafc; margin-top: 4px;")
        theme_sec_box.addWidget(bg_img_lbl)

        img_path_row = QHBoxLayout()
        img_path_row.setSpacing(8)

        self.bg_path_edit = QLineEdit()
        self.bg_path_edit.setReadOnly(True)
        self.bg_path_edit.setPlaceholderText("ยังไม่ได้เลือกรูปภาพ (ใช้สีพื้นหลังล้วน)...")
        saved_bg_path = self.db.get_setting("bg_image_path", "") if self.db else ""
        self.bg_path_edit.setText(saved_bg_path)
        self.bg_path_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        img_path_row.addWidget(self.bg_path_edit, 1)

        browse_bg_btn = QPushButton("📁 เลือกรูป...")
        browse_bg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_bg_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        browse_bg_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {ACCENT_BLUE}; font-weight: bold; padding: 7px 12px;")
        browse_bg_btn.clicked.connect(self.browse_bg_image)
        img_path_row.addWidget(browse_bg_btn, 0)

        clear_bg_btn = QPushButton("🗑 ลบรูป")
        clear_bg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_bg_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        clear_bg_btn.setStyleSheet("background-color: #3f1d24; border: 1px solid #7f1d1d; color: #fca5a5; padding: 7px 10px;")
        clear_bg_btn.clicked.connect(self.clear_bg_image)
        img_path_row.addWidget(clear_bg_btn, 0)

        theme_sec_box.addLayout(img_path_row)

        # Opacity Slider Row
        opacity_box = QVBoxLayout()
        opacity_box.setSpacing(4)

        op_header = QHBoxLayout()
        op_lbl = QLabel("ระดับความโปร่งใสของภาพ (Wallpaper Opacity):")
        op_lbl.setStyleSheet(f"font-size: 13px; font-weight: 600; color: #cbd5e1;")
        op_header.addWidget(op_lbl)
        op_header.addStretch()

        saved_opacity = self.db.get_setting("bg_opacity", 30) if self.db else 30
        self.opacity_val_lbl = QLabel(f"{saved_opacity}%")
        self.opacity_val_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {ACCENT_BLUE};")
        op_header.addWidget(self.opacity_val_lbl)
        opacity_box.addLayout(op_header)

        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(5, 100)
        self.opacity_slider.setValue(saved_opacity)
        self.opacity_slider.valueChanged.connect(self.on_opacity_changed)
        opacity_box.addWidget(self.opacity_slider)

        op_sub = QLabel("💡 ภาพจะซ้อนทับอยู่บนพื้นหลัง (อ้างอิงจากโหมดมืดหรือโหมดขาวที่เลือกไว้) ปรับค่าน้อยเพื่อให้มองเห็นปกเกมชัดเจน")
        op_sub.setWordWrap(True)
        op_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        opacity_box.addWidget(op_sub)

        theme_sec_box.addLayout(opacity_box)
        pg_layout.addLayout(theme_sec_box)

        pg_layout.addStretch()

        # Wrap in borderless scroll area for perfect responsiveness
        scroll_gen = QScrollArea()
        scroll_gen.setWidgetResizable(True)
        scroll_gen.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_gen.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        scroll_gen.viewport().setStyleSheet("background: transparent;")
        scroll_gen.setWidget(page_general)
        self.pages.addWidget(scroll_gen)

        # ==================== Page 2: Software Settings & Icon Mode ====================
        page_software = QWidget()
        psw_layout = QVBoxLayout(page_software)
        psw_layout.setContentsMargins(8, 4, 8, 4)
        psw_layout.setSpacing(18)

        # Section Header
        sec2_head = QVBoxLayout()
        sec2_head.setSpacing(4)
        sec2_title = QLabel("ตั้งค่าคลัง (Library Setting)")
        sec2_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #38bdf8;")
        sec2_desc = QLabel("ปรับแต่งการแสดงผลและพฤติกรรมของโปรแกรมทำงานที่คุณเพิ่มเข้ามาในคลัง")
        sec2_desc.setWordWrap(True)
        sec2_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px;")
        sec2_head.addWidget(sec2_title)
        sec2_head.addWidget(sec2_desc)
        psw_layout.addLayout(sec2_head)

        # Software Display Mode
        sw_disp_box = QVBoxLayout()
        sw_disp_box.setSpacing(10)
        sw_disp_title = QLabel("รูปแบบการแสดงผลสำหรับรายการ Software (Display Mode):")
        sw_disp_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        sw_disp_box.addWidget(sw_disp_title)

        sw_disp_desc = QLabel(
            "การตั้งค่านี้มีผลเฉพาะรายการในแท็บ 'Software' เท่านั้น สำหรับคลังเกมปกติจะยังคงแสดงเป็นภาพปก Cover เสมอ"
        )
        sw_disp_desc.setWordWrap(True)
        sw_disp_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px;")
        sw_disp_box.addWidget(sw_disp_desc)

        self.sw_mode_group = QButtonGroup(self)

        # Radio 1: Icon Mode
        r1_box = QVBoxLayout()
        r1_box.setSpacing(3)
        self.radio_icon = QRadioButton("แสดงเป็นไอคอนของโปรแกรมตรงๆ (Program Icon Mode) [แนะนำ]")
        self.sw_mode_group.addButton(self.radio_icon, 0)
        r1_box.addWidget(self.radio_icon)
        r1_sub = QLabel("ดึงไอคอนโปรแกรมความละเอียดสูง (.exe / .lnk) มาแสดงตรงๆ ปรับขยายขนาดตาม Size Slider ได้อย่างอิสระ")
        r1_sub.setWordWrap(True)
        r1_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 27px;")
        r1_box.addWidget(r1_sub)
        sw_disp_box.addLayout(r1_box)

        # Radio 2: Cover Mode
        r2_box = QVBoxLayout()
        r2_box.setSpacing(3)
        self.radio_cover = QRadioButton("แสดงเป็นรูปภาพหน้าปกแนวตั้ง (Cover Poster Mode)")
        self.sw_mode_group.addButton(self.radio_cover, 1)
        r2_box.addWidget(self.radio_cover)
        r2_sub = QLabel("แสดงเป็นภาพโปสเตอร์อัตราส่วน 600×900 เหมือนเกม สามารถดาวน์โหลดหรืออัปโหลดรูปปกโปรแกรมเองได้")
        r2_sub.setWordWrap(True)
        r2_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 27px;")
        r2_box.addWidget(r2_sub)
        sw_disp_box.addLayout(r2_box)

        current_sw_mode = self.db.get_setting("software_display_mode", "icon") if self.db else "icon"
        if current_sw_mode == "cover":
            self.radio_cover.setChecked(True)
        else:
            self.radio_icon.setChecked(True)

        psw_layout.addLayout(sw_disp_box)

        # Hairline divider
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        psw_layout.addWidget(sep2)

        # System Tray Include Software
        tray_sw_box = QVBoxLayout()
        tray_sw_box.setSpacing(4)
        tray_sw_title = QLabel("การแสดงผลบน System Tray (ถาดงานมุมขวาล่าง):")
        tray_sw_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        tray_sw_box.addWidget(tray_sw_title)

        self.tray_include_sw_cb = QCheckBox("รวมโปรแกรม / Software ในเมนูคลิกขวา System Tray (Include Recent Software)")
        tray_inc_sw = self.db.get_setting("tray_include_software", False) if self.db else False
        self.tray_include_sw_cb.setChecked(tray_inc_sw)
        tray_sw_box.addWidget(self.tray_include_sw_cb)

        # Tray Two-Column Layout Checkbox
        self.tray_two_col_cb = QCheckBox("แยกแสดง Recent Games เป็น 2 คอลัมน์ (คอลัมน์ GameVault / คอลัมน์ Steam)")
        tray_two_col_val = self.db.get_setting("tray_two_column_layout", False) if self.db else False
        self.tray_two_col_cb.setChecked(tray_two_col_val)
        tray_sw_box.addWidget(self.tray_two_col_cb)

        tray_two_col_hint = QLabel("เมื่อเปิดใช้งาน: เมนูคลิกขวาที่ไอคอนถาดงานจะแสดงรายการเล่นล่าสุดแยกเป็น 2 ฝั่งซ้าย-ขวา ระหว่างเกมที่เพิ่มใน GameVault และเกมจากคลัง Steam")
        tray_two_col_hint.setWordWrap(True)
        tray_two_col_hint.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; padding-left: 28px; margin-bottom: 4px;")
        tray_sw_box.addWidget(tray_two_col_hint)

        # Recent items count spinbox
        recent_limit_row = QHBoxLayout()
        recent_limit_row.setContentsMargins(0, 4, 0, 0)
        recent_limit_row.setSpacing(10)
        recent_limit_lbl = QLabel("จำนวนรายการเล่นล่าสุดที่จะแสดงใน System Tray (Recent Items):")
        recent_limit_lbl.setStyleSheet("color: #f8fafc; font-size: 13px;")
        recent_limit_row.addWidget(recent_limit_lbl)

        self.recent_limit_spin = QSpinBox()
        self.recent_limit_spin.setRange(3, 20)
        curr_limit = self.db.get_setting("recent_games_limit", 10) if self.db else 10
        self.recent_limit_spin.setValue(int(curr_limit))
        self.recent_limit_spin.setSuffix(" รายการ")
        self.recent_limit_spin.setFixedWidth(120)
        self.recent_limit_spin.setStyleSheet(f"""
            QSpinBox {{
                background-color: {BG_PANEL};
                color: #f8fafc;
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 13px;
                font-weight: bold;
            }}
            QSpinBox:focus {{
                border-color: {ACCENT_BLUE};
            }}
        """)
        recent_limit_row.addWidget(self.recent_limit_spin)
        recent_limit_row.addStretch()
        tray_sw_box.addLayout(recent_limit_row)

        tray_sw_sub = QLabel("ค่าเริ่มต้น: 10 รายการ (สามารถปรับได้ตั้งแต่ 3 - 20 รายการ เพื่อความรวดเร็วในการเปิดเกม)")
        tray_sw_sub.setWordWrap(True)
        tray_sw_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px; padding-left: 4px;")
        tray_sw_box.addWidget(tray_sw_sub)
        psw_layout.addLayout(tray_sw_box)

        # Hairline divider
        sep_steam = QFrame()
        sep_steam.setFrameShape(QFrame.Shape.HLine)
        sep_steam.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        psw_layout.addWidget(sep_steam)

        # Steam Library Synchronization Section
        steam_sec_box = QVBoxLayout()
        steam_sec_box.setSpacing(10)
        steam_sec_title = QLabel("การเชื่อมต่อและซิงค์คลัง Steam (Steam Synchronization):")
        steam_sec_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        steam_sec_box.addWidget(steam_sec_title)

        steam_sync_row = QHBoxLayout()
        steam_sync_row.setSpacing(14)

        sync_btn_settings = QPushButton("ซิงค์คลัง Steam เดี๋ยวนี้ (Sync Steam)")
        sync_btn_settings.setIcon(get_platform_icon("steam"))
        sync_btn_settings.setIconSize(QtCore.QSize(16, 16))
        sync_btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        sync_btn_settings.setStyleSheet("""
            QPushButton {
                background-color: #0284c7;
                color: #ffffff;
                font-weight: bold;
                border: 1px solid #38bdf8;
                border-radius: 6px;
                padding: 8px 18px;
                font-size: 13px;
            }
            QPushButton:hover {
                background-color: #0369a1;
            }
        """)
        sync_btn_settings.clicked.connect(self.trigger_steam_sync_from_settings)
        steam_sync_row.addWidget(sync_btn_settings)

        steam_sync_hint = QLabel("ตรวจจับเกมที่ติดตั้งในเครื่อง และเกมที่มีในคลัง Steam อัตโนมัติ (100% Local ไม่ต้องล็อกอิน)")
        steam_sync_hint.setWordWrap(True)
        steam_sync_hint.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px;")
        steam_sync_row.addWidget(steam_sync_hint, 1)
        steam_sec_box.addLayout(steam_sync_row)

        self.show_steam_btn_cb = QCheckBox("แสดงปุ่ม 'Sync Steam' บนแถบเครื่องมือหลัก (Show button on main toolbar)")
        saved_show_btn = self.db.get_setting("show_steam_sync_btn", None) if self.db else None
        if saved_show_btn is None:
            has_synced = self.db.get_setting("steam_synced", False) if self.db else False
            self.show_steam_btn_cb.setChecked(not has_synced)
        else:
            self.show_steam_btn_cb.setChecked(bool(saved_show_btn))
        steam_sec_box.addWidget(self.show_steam_btn_cb)

        show_btn_sub = QLabel("ค่าเริ่มต้น: ปิดซ่อนปุ่มอัตโนมัติหลังจากซิงค์ครั้งแรก เพื่อรักษาความสะอาดตาของแถบเมนูด้านบน")
        show_btn_sub.setWordWrap(True)
        show_btn_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; padding-left: 29px;")
        steam_sec_box.addWidget(show_btn_sub)
        psw_layout.addLayout(steam_sec_box)

        # Hairline divider
        sep_demos = QFrame()
        sep_demos.setFrameShape(QFrame.Shape.HLine)
        sep_demos.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        psw_layout.addWidget(sep_demos)

        # Demo & Playtest Filter Section
        demo_sec_box = QVBoxLayout()
        demo_sec_box.setSpacing(4)
        demo_sec_title = QLabel("🚫 การกรองเกมทดลองเล่น / เดโม (Demos & Playtests Filter):")
        demo_sec_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        demo_sec_box.addWidget(demo_sec_title)

        self.hide_demos_cb = QCheckBox("ซ่อนเกมเดโม และเกมทดลองเล่น (Hide Demos, Playtests & Betas) [แนะนำ]")
        hide_demos_val = self.db.get_setting("hide_steam_demos", True) if self.db else True
        self.hide_demos_cb.setChecked(hide_demos_val)
        demo_sec_box.addWidget(self.hide_demos_cb)

        demo_sub = QLabel("กรองเกมที่เป็น Demo, Playtest, Trial, Prologue หรือ Dedicated Server ออกจากคลังเกมหลักเพื่อไม่ให้รกสายตา")
        demo_sub.setWordWrap(True)
        demo_sub.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; padding-left: 29px;")
        demo_sec_box.addWidget(demo_sub)
        psw_layout.addLayout(demo_sec_box)

        psw_layout.addStretch()

        scroll_sw = QScrollArea()
        scroll_sw.setWidgetResizable(True)
        scroll_sw.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_sw.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        scroll_sw.viewport().setStyleSheet("background: transparent;")
        scroll_sw.setWidget(page_software)
        self.pages.addWidget(scroll_sw)

        # ==================== Page 3: SteamGridDB Cover Integration & Tutorial ====================
        page_sgdb = QWidget()
        ps_layout = QVBoxLayout(page_sgdb)
        ps_layout.setContentsMargins(8, 4, 8, 4)
        ps_layout.setSpacing(14)

        # Section Header
        sec3_head = QVBoxLayout()
        sec3_head.setSpacing(4)
        sec3_title = QLabel("เชื่อมต่อ SteamGridDB (Integration)")
        sec3_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #38bdf8;")
        sec3_desc = QLabel("SteamGridDB เป็นคลังภาพปกเกมแนวตั้ง (Vertical 600×900) และ Fan-art คุณภาพสูงที่ใหญ่ที่สุด")
        sec3_desc.setWordWrap(True)
        sec3_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px;")
        sec3_head.addWidget(sec3_title)
        sec3_head.addWidget(sec3_desc)
        ps_layout.addLayout(sec3_head)

        # Tutorial Box (Clean typography-focused walkthrough, no heavy rounded cards)
        tut_layout = QVBoxLayout()
        tut_layout.setSpacing(8)

        tut_header_row = QHBoxLayout()
        tut_title = QLabel("📖 วิธีขอรับ API Key ฟรี (ทำเพียงครั้งเดียว):")
        tut_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
        tut_header_row.addWidget(tut_title)
        tut_header_row.addStretch()

        get_key_btn = QPushButton("🌐 เปิดหน้าขอรับ API Key (steamgriddb.com)")
        get_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        get_key_btn.setStyleSheet(f"background-color: #0c2738; border: 1px solid #1e608f; color: {ACCENT_BLUE}; font-size: 13px; padding: 6px 14px; font-weight: bold;")
        get_key_btn.clicked.connect(lambda: webbrowser.open("https://www.steamgriddb.com/profile/preferences/api"))
        tut_header_row.addWidget(get_key_btn)
        tut_layout.addLayout(tut_header_row)

        steps_text = QLabel(
            "1. กดปุ่มสีฟ้าด้านบนเพื่อเปิดเว็บ <b>steamgriddb.com</b> แล้วล็อกอินด้วยบัญชี Steam ของคุณ (ฟรี ไม่เสียค่าใช้จ่าย)<br>"
            "2. กดที่ <b>รูปโปรไฟล์</b> ของคุณที่มุมขวาบน ➔ เลือกเมนู <b>Preferences</b><br>"
            "3. เลื่อนลงมาด้านล่างสุดที่หัวข้อ <b>API</b> ➔ กดปุ่ม <b>Create Key</b> (สร้างคีย์ใหม่)<br>"
            "4. คัดลอก (Copy) โค้ด API Key ที่ได้ มาวางลงในช่องกรอกด้านล่างนี้<br>"
            "5. กดปุ่ม <b>🧪 ทดสอบการเชื่อมต่อ</b> เพื่อยืนยันว่าใช้งานได้ แล้วกด <b>💾 บันทึกการตั้งค่า</b>"
        )
        steps_text.setWordWrap(True)
        steps_text.setStyleSheet(f"color: #cbd5e1; font-size: 13px; line-height: 1.7; padding-left: 4px;")
        tut_layout.addWidget(steps_text)
        ps_layout.addLayout(tut_layout)

        # Hairline divider
        sep3 = QFrame()
        sep3.setFrameShape(QFrame.Shape.HLine)
        sep3.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        ps_layout.addWidget(sep3)

        # API Key Input Row
        input_box = QVBoxLayout()
        input_box.setSpacing(8)

        input_lbl = QLabel("SteamGridDB API Key:")
        input_lbl.setStyleSheet("font-size: 13.5px; font-weight: bold; color: #f8fafc;")
        input_box.addWidget(input_lbl)

        self.key_input = QLineEdit()
        self.key_input.setPlaceholderText("วาง SteamGridDB API Key ที่นี่ (ตัวอย่าง: 1a2b3c4d5e...)...")
        saved_key = self.db.get_setting("sgdb_api_key", "") if self.db else ""
        self.key_input.setText(saved_key)
        input_box.addWidget(self.key_input)

        # Status & Test Button Row
        status_row = QHBoxLayout()
        status_row.setSpacing(10)

        self.status_lbl = QLabel()
        if saved_key:
            self.status_lbl.setText("Status: 🔑 มีการบันทึก API Key แล้ว")
            self.status_lbl.setStyleSheet(f"color: {ACCENT_GREEN}; font-size: 13px; font-weight: bold;")
        else:
            self.status_lbl.setText("Status: ⚠️ ยังไม่ได้ตั้งค่า API Key (จะใช้การค้นหาภาพจาก Steam Store เป็นหลัก)")
            self.status_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px;")
        status_row.addWidget(self.status_lbl)
        status_row.addStretch()

        test_btn = QPushButton("🧪 ทดสอบการเชื่อมต่อ (Test Connection)")
        test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        test_btn.setStyleSheet(f"background-color: {BG_CARD}; border: 1px solid {BORDER_HOVER}; color: {TEXT_PRIMARY}; font-size: 13px; padding: 7px 16px; font-weight: bold;")
        test_btn.clicked.connect(self.test_key)
        status_row.addWidget(test_btn)
        input_box.addLayout(status_row)

        ps_layout.addLayout(input_box)
        ps_layout.addStretch()

        self.pages.addWidget(page_sgdb)

        # ==================== Page 4: Updates & About ====================
        page_about = QWidget()
        pa_layout = QVBoxLayout(page_about)
        pa_layout.setContentsMargins(8, 4, 8, 4)
        pa_layout.setSpacing(14)

        # Section 1: Header
        sec4_head = QVBoxLayout()
        sec4_head.setSpacing(4)
        sec4_title = QLabel("อัพเดท (Update)")
        sec4_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #38bdf8;")
        sec4_desc = QLabel("GameVault - Game & Software Library by MeN9CH")
        sec4_desc.setWordWrap(True)
        sec4_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px;")
        sec4_head.addWidget(sec4_title)
        sec4_head.addWidget(sec4_desc)
        pa_layout.addLayout(sec4_head)

        # Divider 1
        sep_a1 = QFrame()
        sep_a1.setFrameShape(QFrame.Shape.HLine)
        sep_a1.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pa_layout.addWidget(sep_a1)

        # Section 2: Version & Update Controls (Clean flat layout, NO boxes)
        upd_sec = QVBoxLayout()
        upd_sec.setSpacing(10)

        curr_ver = updater.get_current_version()
        v_lbl = QLabel(f"🏷️ เวอร์ชันปัจจุบัน: <b style='color: #38bdf8;'>v{curr_ver}</b> &nbsp;&nbsp;|&nbsp;&nbsp; 👤 ผู้พัฒนา: <b>MeN9CH</b> &nbsp;&nbsp;|&nbsp;&nbsp; 🌐 <a style='color: #60a5fa;' href='https://github.com/zepiam/GameVault'>GitHub Repository</a>")
        v_lbl.setOpenExternalLinks(True)
        v_lbl.setStyleSheet("font-size: 13.5px;")
        upd_sec.addWidget(v_lbl)

        self.auto_update_cb = QCheckBox("ตรวจสอบการอัปเดตอัตโนมัติเมื่อเปิดโปรแกรม (Auto-check on startup)")
        self.auto_update_cb.setChecked(self.db.get_setting("auto_check_updates", True) if self.db else True)
        self.auto_update_cb.setCursor(Qt.CursorShape.PointingHandCursor)
        upd_sec.addWidget(self.auto_update_cb)

        check_row = QHBoxLayout()
        check_row.setSpacing(12)

        self.check_update_btn = QPushButton("🔄 ตรวจสอบการอัปเดตทันที (Check for Updates)")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {BG_CARD};
                border: 1px solid {ACCENT_BLUE};
                color: {ACCENT_BLUE};
                font-weight: bold;
                padding: 8px 18px;
                font-size: 13px;
                border-radius: 6px;
            }}
            QPushButton:hover {{
                background-color: #1e3a5f;
                color: #ffffff;
            }}
        """)
        self.check_update_btn.clicked.connect(self.manual_check_update)
        check_row.addWidget(self.check_update_btn)

        self.update_status_lbl = QLabel("")
        self.update_status_lbl.setStyleSheet("font-size: 13px; color: #94a3b8;")
        check_row.addWidget(self.update_status_lbl)
        check_row.addStretch()
        upd_sec.addLayout(check_row)

        pa_layout.addLayout(upd_sec)

        # Divider 2
        sep_a2 = QFrame()
        sep_a2.setFrameShape(QFrame.Shape.HLine)
        sep_a2.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        pa_layout.addWidget(sep_a2)

        # Section 3: 1-Click Windows Defender Exclusion (Design 2: Modern Settings Row)
        sec_antivirus = QVBoxLayout()
        sec_antivirus.setSpacing(12)

        # Main Row (Left: Info & Path, Right: Button & Status)
        row_main = QHBoxLayout()
        row_main.setSpacing(24)

        # Left Column
        col_left = QVBoxLayout()
        col_left.setSpacing(4)

        av_title = QLabel("🛡️ ข้อยกเว้น Windows Defender (Exclusion)")
        av_title.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: bold;")
        col_left.addWidget(av_title)

        av_desc = QLabel("ป้องกันไม่ให้แอนตี้ไวรัสลบไฟล์อัปเดตหรือตัวโปรแกรม GameVault")
        av_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12.5px;")
        col_left.addWidget(av_desc)

        folder_p, exe_n = self.get_app_exclusion_targets()
        path_row = QHBoxLayout()
        path_row.setSpacing(6)
        path_lbl = QLabel("โฟลเดอร์เป้าหมาย:")
        path_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        path_val = QLabel(f"{folder_p}\\{exe_n}")
        path_val.setStyleSheet("color: #38bdf8; font-size: 12px; font-family: 'Consolas', 'Segoe UI', monospace; font-weight: 600;")
        path_row.addWidget(path_lbl)
        path_row.addWidget(path_val)
        path_row.addStretch()
        col_left.addLayout(path_row)

        row_main.addLayout(col_left, stretch=1)

        # Right Column (Button & Status)
        col_right = QVBoxLayout()
        col_right.setSpacing(6)
        col_right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.one_click_btn = QPushButton("⚡ 1-Click Exclusion")
        self.one_click_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.one_click_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0284c7, stop:1 #0369a1);
                color: #ffffff;
                border: 1px solid #38bdf8;
                border-radius: 6px;
                padding: 9px 24px;
                font-size: 13.5px;
                font-weight: bold;
                min-width: 170px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #38bdf8, stop:1 #0284c7);
                border: 1px solid #7dd3fc;
            }
            QPushButton:pressed {
                background: #0369a1;
            }
        """)
        self.one_click_btn.clicked.connect(self.apply_one_click_exclusion)
        col_right.addWidget(self.one_click_btn)

        self.def_status_badge = QLabel()
        self.def_status_badge.setStyleSheet("font-size: 12px; font-weight: 500;")
        self.def_status_badge.setAlignment(Qt.AlignmentFlag.AlignRight)
        col_right.addWidget(self.def_status_badge)

        row_main.addLayout(col_right)
        sec_antivirus.addLayout(row_main)

        # Sub-divider
        sep_sub = QFrame()
        sep_sub.setFrameShape(QFrame.Shape.HLine)
        sep_sub.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        sec_antivirus.addWidget(sep_sub)

        # Clean Notice Banner (Single subtle background band, NO borders)
        uac_banner = QFrame()
        uac_banner.setStyleSheet("""
            background-color: #162232;
            border: none;
            border-radius: 6px;
        """)
        ub_layout = QVBoxLayout(uac_banner)
        ub_layout.setSpacing(3)
        ub_layout.setContentsMargins(12, 8, 12, 8)

        warn_head = QLabel("⚠️ ข้อควรระวัง: เมื่อมีหน้าต่างขอสิทธิ์ (UAC) เด้งขึ้นมาเต็มจอ ให้กด \"Yes\" เพื่อยืนยัน")
        warn_head.setStyleSheet("color: #fb923c; font-size: 12.5px; font-weight: bold;")
        ub_layout.addWidget(warn_head)

        warn_desc = QLabel("หากมีการย้ายโฟลเดอร์ในอนาคต ให้มากดปุ่ม 1-Click ด้านบนนี้ใหม่อีกครั้งเพื่ออัปเดตปลายทาง")
        warn_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        ub_layout.addWidget(warn_desc)

        sec_antivirus.addWidget(uac_banner)

        # Bottom row: manual button + info
        bot_row = QHBoxLayout()
        open_sec_btn = QPushButton("⚙️ เปิดหน้า Windows Security แบบแมนนวล (Manual Settings)")
        open_sec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_sec_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                border: none;
                color: #64748b;
                font-size: 12px;
                text-align: left;
                padding: 2px 0px;
            }}
            QPushButton:hover {{
                color: {TEXT_PRIMARY};
                text-decoration: underline;
            }}
        """)
        open_sec_btn.clicked.connect(lambda: subprocess.Popen(["cmd.exe", "/c", "start windowsdefender:"], shell=False))
        bot_row.addWidget(open_sec_btn)
        bot_row.addStretch()

        note_lbl = QLabel("* ปลอดภัย 100% พัฒนาโดย MeN9CH เพื่อไม่ให้โดนดักว่าเป็นโปรแกรมอันตราย")
        note_lbl.setStyleSheet("color: #475569; font-size: 11.5px;")
        bot_row.addWidget(note_lbl)
        sec_antivirus.addLayout(bot_row)

        pa_layout.addLayout(sec_antivirus)
        pa_layout.addStretch()

        self.pages.addWidget(page_about)

        body_layout.addWidget(self.pages, stretch=1)
        main_layout.addLayout(body_layout, stretch=1)

        # Bottom Separator
        bottom_sep = QFrame()
        bottom_sep.setFrameShape(QFrame.Shape.HLine)
        bottom_sep.setStyleSheet("background-color: #1e293b; border: none; max-height: 1px;")
        main_layout.addWidget(bottom_sep)

        # ---------------- Bottom Action Bar ----------------
        btn_box = QHBoxLayout()
        btn_box.setSpacing(12)
        btn_box.addStretch()

        cancel_btn = QPushButton("✕ ยกเลิก (Cancel)")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(f"background-color: transparent; color: {TEXT_MUTED}; border: 1px solid {BORDER_DEFAULT}; font-size: 13px; padding: 8px 18px;")
        cancel_btn.clicked.connect(self.reject)
        btn_box.addWidget(cancel_btn)

        save_btn = QPushButton("💾 บันทึกการตั้งค่า (Save Settings)")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"background-color: {ACCENT_GREEN}; color: white; font-weight: bold; font-size: 13px; padding: 8px 22px; border-radius: 6px;")
        save_btn.clicked.connect(self.save_settings)
        btn_box.addWidget(save_btn)

        main_layout.addLayout(btn_box)
        self.update_exclusion_status_ui()

    def _nav_btn_style(self, active: bool) -> str:
        if active:
            return f"""
                QPushButton {{
                    background-color: #1e293b;
                    border: none;
                    border-left: 3px solid #38bdf8;
                    border-radius: 4px;
                    padding: 10px 14px;
                    color: #38bdf8;
                    font-weight: bold;
                    font-size: 13px;
                    text-align: left;
                    font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
                }}
            """
        else:
            return f"""
                QPushButton {{
                    background-color: transparent;
                    border: none;
                    border-left: 3px solid transparent;
                    border-radius: 4px;
                    padding: 10px 14px;
                    color: {TEXT_MUTED};
                    font-weight: 500;
                    font-size: 13px;
                    text-align: left;
                    font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif;
                }}
                QPushButton:hover {{
                    background-color: #162030;
                    color: {TEXT_PRIMARY};
                }}
            """

    def switch_page(self, idx: int):
        self.pages.setCurrentIndex(idx)
        for i, btn in enumerate(self.nav_btns):
            btn.setStyleSheet(self._nav_btn_style(i == idx))
        if idx == 3:
            self.update_exclusion_status_ui()

    def refresh_folder_list(self):
        self.folder_list.clear()
        if self.db:
            folders = self.db.get_monitored_folders()
            for f in folders:
                self.folder_list.addItem(f)

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Game Folder to Monitor")
        if folder and self.db:
            if self.db.add_monitored_folder(folder):
                self.refresh_folder_list()
            else:
                QMessageBox.information(self, "Notice", "โฟลเดอร์นี้มีอยู่ในรายการติดตามอยู่แล้ว")

    def remove_folder(self):
        current_item = self.folder_list.currentItem()
        if current_item and self.db:
            folder = current_item.text()
            self.db.remove_monitored_folder(folder)
            self.refresh_folder_list()

    def test_key(self):
        key = self.key_input.text().strip()
        if not key:
            self.status_lbl.setText("❌ กรุณาวาง API Key ก่อนกดทดสอบ")
            self.status_lbl.setStyleSheet("color: #ef4444; font-size: 13px;")
            return
        self.status_lbl.setText("⏳ กำลังทดสอบเชื่อมต่อไปยัง SteamGridDB...")
        self.status_lbl.setStyleSheet(f"color: {ACCENT_BLUE}; font-size: 13px;")
        QApplication.processEvents()

        ok, msg = cover_fetcher.test_steamgriddb_key(key)
        if ok:
            self.status_lbl.setText("✅ API Key ใช้งานได้สมบูรณ์ (Connected)")
            self.status_lbl.setStyleSheet(f"color: {ACCENT_GREEN}; font-weight: bold; font-size: 13px;")
            QMessageBox.information(self, "Success", "SteamGridDB API Key ถูกต้องและเชื่อมต่อสำเร็จ!")
        else:
            self.status_lbl.setText(f"❌ {msg}")
            self.status_lbl.setStyleSheet("color: #ef4444; font-size: 13px;")
            QMessageBox.warning(self, "Verification Failed", f"SteamGridDB API Key ไม่ถูกต้องหรือเชื่อมต่อไม่ได้:\n{msg}")

    def manual_check_update(self):
        self.check_update_btn.setEnabled(False)
        self.update_status_lbl.setText("⏳ กำลังตรวจสอบเวอร์ชันล่าสุดจาก GitHub...")
        self.update_status_lbl.setStyleSheet("color: #94a3b8; font-size: 13px;")
        QApplication.processEvents()

        try:
            update_info = updater.check_for_updates()
            if update_info:
                new_v = update_info.get("version", "")
                self.update_status_lbl.setText(f"🎉 พบเวอร์ชันใหม่: v{new_v}!")
                self.update_status_lbl.setStyleSheet("color: #22c55e; font-weight: bold; font-size: 13px;")
                dlg = updater.UpdateDialog(update_info, parent=self)
                exec_dialog(dlg)
            else:
                curr_v = updater.get_current_version()
                self.update_status_lbl.setText(f"✅ คุณกำลังใช้งานเวอร์ชันล่าสุดแล้ว (v{curr_v})")
                self.update_status_lbl.setStyleSheet("color: #22c55e; font-weight: bold; font-size: 13px;")
                QMessageBox.information(
                    self, "ไม่มีอัปเดตใหม่",
                    f"GameVault เวอร์ชันปัจจุบันของคุณ (v{curr_v}) เป็นเวอร์ชันล่าสุดแล้วครับ!"
                )
        except Exception as e:
            self.update_status_lbl.setText(f"❌ ไม่สามารถตรวจสอบได้: {e}")
            self.update_status_lbl.setStyleSheet("color: #ef4444; font-size: 13px;")
        finally:
            self.check_update_btn.setEnabled(True)

    def on_opacity_changed(self, val: int):
        self.opacity_val_lbl.setText(f"{val}%")
        self.preview_appearance()

    def on_theme_changed(self):
        self.preview_appearance()

    def browse_bg_image(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "เลือกรูปภาพพื้นหลัง (Select Background Image)",
            "",
            "Image Files (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if file_path:
            self.bg_path_edit.setText(file_path)
            self.preview_appearance()

    def clear_bg_image(self):
        self.bg_path_edit.clear()
        self.preview_appearance()

    def preview_appearance(self):
        if not self.main_window:
            return
        theme = "light" if self.radio_light.isChecked() else "dark"
        bg_path = self.bg_path_edit.text().strip()
        opacity = self.opacity_slider.value() / 100.0
        if hasattr(self.main_window, 'central_bg_widget'):
            self.main_window.central_bg_widget.update_settings(theme, bg_path, opacity)

    def reject(self):
        # Revert live preview back to initial settings if cancelled
        if self.main_window and hasattr(self.main_window, 'central_bg_widget'):
            self.main_window.central_bg_widget.update_settings(
                self._initial_theme,
                self._initial_bg_path,
                self._initial_opacity / 100.0
            )
        super().reject()

    def save_settings(self):
        key = self.key_input.text().strip()
        run_startup = self.run_startup_cb.isChecked()
        min_tray = self.min_tray_close_cb.isChecked()
        set_windows_autostart(run_startup)

        if self.db:
            self.db.set_setting("sgdb_api_key", key)
            self.db.set_setting("auto_scan_on_startup", self.auto_scan_cb.isChecked())
            self.db.set_setting("show_source_badges", self.show_badges_cb.isChecked())
            self.db.set_setting("run_on_startup", run_startup)
            self.db.set_setting("minimize_to_tray_on_close", min_tray)
            sw_mode = "cover" if self.radio_cover.isChecked() else "icon"
            self.db.set_setting("software_display_mode", sw_mode)
            self.db.set_setting("tray_include_software", self.tray_include_sw_cb.isChecked())
            if hasattr(self, 'tray_two_col_cb'):
                self.db.set_setting("tray_two_column_layout", self.tray_two_col_cb.isChecked())
            if hasattr(self, 'recent_limit_spin'):
                self.db.set_setting("recent_games_limit", self.recent_limit_spin.value())
            self.db.set_setting("auto_check_updates", self.auto_update_cb.isChecked())

            # Save Theme & Custom Wallpaper Settings
            theme_mode = "light" if self.radio_light.isChecked() else "dark"
            self.db.set_setting("theme_mode", theme_mode)
            self.db.set_setting("bg_image_path", self.bg_path_edit.text().strip())
            self.db.set_setting("bg_opacity", self.opacity_slider.value())

            # Save Steam & Demo Settings
            if hasattr(self, 'show_steam_btn_cb'):
                self.db.set_setting("show_steam_sync_btn", self.show_steam_btn_cb.isChecked())
            if hasattr(self, 'hide_demos_cb'):
                self.db.set_setting("hide_steam_demos", self.hide_demos_cb.isChecked())

            # Save Tray Icon Theme
            tray_theme = "auto"
            if self.radio_tray_white.isChecked():
                tray_theme = "white"
            elif self.radio_tray_dark.isChecked():
                tray_theme = "dark"
            self.db.set_setting("tray_icon_theme", tray_theme)
            if self.main_window:
                self.main_window.update_tray_icon()
                self.main_window.update_steam_btn_visibility()
                self.main_window.rearrange_grid()

        self.accept()

    def trigger_steam_sync_from_settings(self):
        if not self.main_window:
            return
        self.accept()
        QtCore.QTimer.singleShot(150, self.main_window.start_steam_sync)

    def get_app_exclusion_targets(self) -> Tuple[Path, str]:
        """Dynamically detects the application directory and executable name."""
        if getattr(sys, 'frozen', False):
            exe_p = Path(sys.executable).resolve()
            return exe_p.parent, exe_p.name
        app_dir = Path(__file__).resolve().parent
        return app_dir, "GameVault.exe"

    def check_exclusion_status(self) -> str:
        """Checks if the app was previously excluded or if it was relocated."""
        saved = self.db.get_setting("last_defender_excluded_path", None) if self.db else None
        if not saved:
            return "not_configured"
        cur_dir, _ = self.get_app_exclusion_targets()
        if os.path.normpath(str(cur_dir)).lower() != os.path.normpath(str(saved)).lower():
            return "relocated"
        return "active"

    def update_exclusion_status_ui(self):
        """Updates the status text reflecting current Windows Defender exclusion state."""
        st = self.check_exclusion_status()
        if st == "active":
            self.def_status_badge.setText("🟢 สถานะ: ได้รับการยกเว้นแล้ว")
            self.def_status_badge.setStyleSheet("color: #22c55e; font-size: 12px; font-weight: bold;")
        elif st == "relocated":
            self.def_status_badge.setText("⚠️ [เตือน] ตรวจพบการย้ายโฟลเดอร์")
            self.def_status_badge.setStyleSheet("color: #eab308; font-size: 12px; font-weight: bold;")
        else:
            self.def_status_badge.setText("⚪ สถานะ: ยังไม่ได้ตั้งค่า")
            self.def_status_badge.setStyleSheet("color: #94a3b8; font-size: 12px;")

    def apply_one_click_exclusion(self):
        """Executes elevated PowerShell command to add current directory & exe to Windows Defender exclusions."""
        folder_p, exe_n = self.get_app_exclusion_targets()
        dir_str = str(folder_p).replace("'", "''")
        exe_str = exe_n.replace("'", "''")
        ps_cmd = (
            f"Add-MpPreference -ExclusionPath '{dir_str}'; "
            f"Add-MpPreference -ExclusionProcess '{exe_str}'"
        )
        runner_cmd = (
            f'Start-Process powershell -ArgumentList '
            f'\'-NoProfile -ExecutionPolicy Bypass -Command "{ps_cmd}"\' '
            f'-Verb RunAs'
        )
        try:
            subprocess.Popen(["powershell", "-Command", runner_cmd], shell=False)
            if self.db:
                self.db.set_setting("last_defender_excluded_path", str(folder_p))
            QMessageBox.information(
                self,
                "ขอสิทธิ์ Administrator (UAC)",
                "ระบบกำลังส่งคำสั่งไปยัง Windows Defender\n\n"
                "👉 เมื่อมีหน้าต่างขอสิทธิ์ (UAC) เด้งขึ้นมาเต็มจอ กรุณากด 'Yes' เพื่อยืนยันการตั้งค่าครับ!"
            )
            self.update_exclusion_status_ui()
        except Exception as e:
            QMessageBox.warning(self, "Error", f"ไม่สามารถส่งคำสั่งได้: {e}")



class OnlineCoverDialog(QDialog):
    """
    Dialog allowing user to:
    1. Search online by typing game title directly from Steam Store or SteamGridDB (showing visual poster previews).
    2. Paste a Steam Store Link / AppID OR direct image URL from any website (.jpg, .png, SteamGridDB, IGDB, etc.)
       which will be automatically downloaded and resized to 600x900.
    """
    def __init__(self, current_name: str, target_cover_path: Optional[str] = None, db=None, parent=None):
        super().__init__(parent)
        self.target_cover_path = target_cover_path
        self.db = db
        self.custom_image_applied = False
        self.setWindowTitle("Search Game Covers Online")
        self.setMinimumSize(920, 700)
        self.setStyleSheet(f"""
            QDialog {{ background-color: {BG_MAIN}; color: {TEXT_PRIMARY}; }}
            QLabel {{ color: {TEXT_PRIMARY}; }}
            QLineEdit {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 8px 12px;
                color: {TEXT_PRIMARY};
                font-size: 13px;
            }}
            QLineEdit:focus {{ border-color: {ACCENT_BLUE}; }}
            QComboBox {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 6px 12px;
                color: {TEXT_PRIMARY};
                font-weight: bold;
            }}
            QComboBox QAbstractItemView {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                selection-background-color: {BG_CARD_HOVER};
            }}
            QPushButton {{
                background-color: {ACCENT_BLUE};
                color: #0b1320;
                font-weight: bold;
                border-radius: 6px;
                padding: 8px 16px;
                font-size: 13px;
            }}
            QPushButton:hover {{ background-color: #7dd3fc; }}
            QScrollArea {{ border: none; background-color: transparent; }}
        """)

        self.net_manager = QNetworkAccessManager(self)
        self.selected_appid: Optional[int] = None
        self.selected_details: Optional[Dict] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        # Mode 1: Unified Search (Steam Store + SteamGridDB)
        title_box = QLabel("🔍 Method 1: Search Online Covers (แสดงทั้ง Steam Store Official และ SteamGridDB Fan-Art)")
        title_box.setStyleSheet(f"font-weight: bold; font-size: 14px; color: {ACCENT_BLUE};")
        layout.addWidget(title_box)

        search_bar = QHBoxLayout()
        search_bar.setSpacing(8)

        self.search_input = QLineEdit(current_name)
        self.search_input.setPlaceholderText("พิมพ์ชื่อเกมเพื่อค้นหาปก (e.g. Rune Factory 3 Special)...")
        self.search_input.returnPressed.connect(self.perform_name_search)
        search_bar.addWidget(self.search_input)

        search_btn = QPushButton("🔍 Search All")
        search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        search_btn.clicked.connect(self.perform_name_search)
        search_bar.addWidget(search_btn)

        open_web_btn = QPushButton("🌐 Open SGDB Web")
        open_web_btn.setToolTip("เปิดหน้าค้นหาบนเว็บไซต์ SteamGridDB เพื่อดูภาพเพิ่มเติม")
        open_web_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_web_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY};")
        open_web_btn.clicked.connect(self.open_current_search_in_browser)
        search_bar.addWidget(open_web_btn)

        self.sgdb_key_btn = QPushButton("🔑 SGDB Key")
        self.sgdb_key_btn.setToolTip("ตั้งค่าหรือทดสอบ SteamGridDB API key")
        self.sgdb_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_sgdb_key_btn_appearance()
        self.sgdb_key_btn.clicked.connect(self.prompt_sgdb_api_key)
        search_bar.addWidget(self.sgdb_key_btn)

        layout.addLayout(search_bar)

        # Mode 2: Paste Steam URL or Direct Image URL
        url_box_lbl = QLabel("🔗 Method 2: Paste Steam Link / AppID หรือ ลิงก์รูปภาพเว็บอื่น (Direct Image URL)")
        url_box_lbl.setStyleSheet(f"font-weight: bold; font-size: 14px; color: {ACCENT_BLUE}; margin-top: 4px;")
        layout.addWidget(url_box_lbl)

        url_bar = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste Steam URL / AppID หรือ ลิงก์รูปภาพ (.jpg, .png, SteamGridDB, IGDB ฯลฯ)...")
        self.url_input.returnPressed.connect(self.fetch_by_url_or_id)
        url_btn = QPushButton("Fetch from Link")
        url_btn.setStyleSheet(f"background-color: {ACCENT_GREEN}; color: white;")
        url_btn.clicked.connect(self.fetch_by_url_or_id)
        url_bar.addWidget(self.url_input)
        url_bar.addWidget(url_btn)
        layout.addLayout(url_bar)

        # Status Label
        self.status_label = QLabel("Search results with preview covers will appear below:")
        self.status_label.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; margin-top: 4px;")
        layout.addWidget(self.status_label)

        # Scroll Area for Results
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.results_container = QWidget()
        self.results_layout = QGridLayout(self.results_container)
        self.results_layout.setSpacing(14)
        self.results_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll.setWidget(self.results_container)
        layout.addWidget(self.scroll)

        # Perform initial search if name provided
        if current_name.strip():
            QtCore.QTimer.singleShot(150, self.perform_name_search)

    def update_sgdb_key_btn_appearance(self):
        has_key = bool(self.db.get_setting("sgdb_api_key", "")) if self.db else False
        if has_key:
            self.sgdb_key_btn.setText("🔑 SGDB Key (Active)")
            self.sgdb_key_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {BG_PANEL};
                    border: 1px solid {ACCENT_GREEN};
                    color: {ACCENT_GREEN};
                    font-size: 11px;
                    font-weight: bold;
                    padding: 6px 12px;
                    border-radius: 6px;
                }}
                QPushButton:hover {{ background-color: {BG_CARD}; }}
            """)
        else:
            self.sgdb_key_btn.setText("🔑 ใส่ SGDB Key")
            self.sgdb_key_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {BG_PANEL};
                    border: 1px solid {ACCENT_BLUE};
                    color: {ACCENT_BLUE};
                    font-size: 11px;
                    font-weight: bold;
                    padding: 6px 12px;
                    border-radius: 6px;
                }}
                QPushButton:hover {{ background-color: {BG_CARD}; }}
            """)

    def prompt_sgdb_api_key(self):
        dlg = SettingsDialog(self.db, parent=self)
        if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
            self.update_sgdb_key_btn_appearance()
            if self.search_input.text().strip():
                self.perform_name_search()

    def open_current_search_in_browser(self):
        query = self.search_input.text().strip()
        if not query:
            return
        webbrowser.open(f"https://www.steamgriddb.com/search/grids?term={urllib.parse.quote(query)}")

    def perform_name_search(self):
        query = self.search_input.text().strip()
        if not query:
            return

        # Clear existing cards
        for i in reversed(range(self.results_layout.count())):
            w = self.results_layout.itemAt(i).widget()
            if w:
                w.setParent(None)

        self.status_label.setText(f"⏳ กำลังค้นหาปกเกมจากทั้ง Steam Store และ SteamGridDB สำหรับ '{query}'...")
        QApplication.processEvents()

        # 1. Fetch from Steam Store (Official)
        steam_results = cover_fetcher.search_steam_games(query, max_results=6)

        # 2. Fetch from SteamGridDB (Custom / Fan-art) if API key configured
        api_key = self.db.get_setting("sgdb_api_key", "") if self.db else ""
        sgdb_results = []
        if api_key:
            sgdb_results = cover_fetcher.search_steamgriddb_covers(query, api_key, max_results=12)

        # Merge results: Steam Official first, followed by SteamGridDB custom covers
        all_results = steam_results + sgdb_results

        if not all_results:
            msg = f"ไม่พบปกเกมสำหรับ '{query}' (ลองพิมพ์ชื่อเกมแบบอื่น หรือกด '🌐 Open SGDB Web' เพื่อเปิดเว็บดูได้ครับ)"
            if not api_key:
                msg += " | 💡 Tip: ยังไม่ได้ใส่ SteamGridDB API Key (กด '🔑 ใส่ SGDB Key' เพื่อเปิดใช้งาน)"
            self.status_label.setText(msg)
            return

        status_msg = f"พบทั้งหมด {len(all_results)} ปก (Steam Store: {len(steam_results)} ปก | SteamGridDB: {len(sgdb_results)} ปก) — คลิกที่ภาพเพื่อเลือกใช้ได้ทันที:"
        if not api_key:
            status_msg += "  [💡 Tip: ยังไม่ได้ใส่ SGDB Key - กดปุ่ม '🔑 ใส่ SGDB Key' เพื่อดึงปก Community เพิ่มเติม]"
        self.status_label.setText(status_msg)

        for idx, item in enumerate(all_results):
            card = CoverResultCard(item, self.net_manager)
            card.chosen.connect(self.select_item)
            row = idx // 3
            col = idx % 3
            self.results_layout.addWidget(card, row, col)

    def fetch_by_url_or_id(self):
        try:
            text = self.url_input.text().strip()
            if not text:
                return

            # 1. Check if it's a Steam Store Link or AppID
            appid = cover_fetcher.extract_steam_appid(text)
            if appid:
                self.status_label.setText(f"Fetching details for AppID {appid} from Steam...")
                QApplication.processEvents()
                details = cover_fetcher.get_steam_app_details(appid)
                self.selected_appid = appid
                self.selected_details = details or {"appid": appid}
                self.accept()
                return

            # 2. Check if it's an Image URL from any external website
            if text.startswith('http://') or text.startswith('https://'):
                self.status_label.setText("Downloading and resizing image to 600x900...")
                QApplication.processEvents()

                dest = self.target_cover_path or str(
                    get_app_dir() / "covers" / f"custom_web_{int(time.time()*1000)}.jpg"
                )
                success = cover_fetcher.download_and_process_image_url(text, dest, 600, 900)
                if success:
                    self.custom_image_applied = True
                    self.target_cover_path = dest
                    self.accept()
                    return
                else:
                    QMessageBox.warning(
                        self, "Download Failed",
                        "Could not download or open image from this URL.\n"
                        "Please verify that the link points to a valid public image (.jpg, .png, .webp, SteamGridDB, IGDB, etc.)."
                    )
                    return

            QMessageBox.warning(
                self, "Invalid Input",
                "Please paste a valid Steam Store URL, Steam AppID, or direct Image URL (http/https)."
            )
        except Exception as e:
            print(f"[fetch_by_url_or_id] Error: {e}")
            QMessageBox.critical(self, "Error", f"Failed to process URL or Steam ID:\n{e}")

    def select_item(self, item: Dict):
        if item.get('source') == 'steamgriddb':
            dest = self.target_cover_path or str(
                get_app_dir() / "covers" / f"custom_sgdb_{int(time.time()*1000)}.jpg"
            )
            poster_url = item.get('poster_url')
            if poster_url and cover_fetcher.download_and_process_image_url(poster_url, dest, 600, 900):
                self.custom_image_applied = True
                self.target_cover_path = dest
                self.accept()
                return
            else:
                QMessageBox.warning(self, "Error", "Failed to download cover from SteamGridDB.")
                return

        if item.get('appid'):
            self.selected_appid = item['appid']
            self.selected_details = cover_fetcher.get_steam_app_details(item['appid'])
            self.accept()
            return

        self.accept()


class BorderColorDialog(QDialog):
    """
    Dialog allowing user to:
    1. Select a border color for this game.
    2. FREELY NAME each border color with their own custom category / meaning!
    3. Add new colors or delete colors.
    4. Clear border color (Default).
    """
    def __init__(self, current_color: Optional[str] = None, game_name: str = "", db=None, parent=None):
        super().__init__(parent)
        self.selected_color: Optional[str] = current_color
        self.db = db
        self.setWindowTitle("🎨 ตั้งชื่อหมวดหมู่ & เลือกสีกรอบ (Card Border Color)")
        self.setMinimumSize(560, 520)
        self.setStyleSheet(f"""
            QDialog {{ background-color: {BG_MAIN}; color: {TEXT_PRIMARY}; }}
            QLabel {{ color: {TEXT_PRIMARY}; }}
            QPushButton {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                color: {TEXT_PRIMARY};
                font-weight: bold;
                border-radius: 6px;
                padding: 6px 12px;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background-color: {BG_CARD};
                border-color: {BORDER_HOVER};
            }}
            QLineEdit {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 4px;
                padding: 5px 8px;
                font-size: 12px;
            }}
            QLineEdit:focus {{
                border-color: {ACCENT_BLUE};
            }}
        """)

        # Load categories from DB or defaults
        if self.db:
            raw_cats = self.db.get_border_categories()
            self.categories = [dict(c) for c in raw_cats]
        else:
            self.categories = [dict(c) for c in DEFAULT_BORDER_CATEGORIES]

        self.category_inputs = []  # list of (index, QLineEdit)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title = QLabel(f"🎨 เลือกสีกรอบสำหรับ '{game_name}'" if game_name else "🎨 สีกรอบและการจัดหมวดหมู่เกม")
        title.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {TEXT_PRIMARY};")
        layout.addWidget(title)

        desc = QLabel(
            "คุณสามารถ<b>ตั้งชื่อหมวดหมู่ให้กับแต่ละสีได้เอง</b>ตามใจชอบ (เช่น เล่นจบแล้ว, RPG, เล่นกับเพื่อน ฯลฯ) "
            "และเลือกสีที่ต้องการใช้กับการ์ดเกมนี้:"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; line-height: 1.4;")
        layout.addWidget(desc)

        # Preview swatch box
        self.preview_frame = QFrame()
        self.preview_frame.setFixedHeight(46)
        p_lay = QHBoxLayout(self.preview_frame)
        p_lay.setContentsMargins(14, 4, 14, 4)
        self.preview_lbl = QLabel()
        self.preview_lbl.setStyleSheet("font-weight: bold; font-size: 13px;")
        p_lay.addWidget(self.preview_lbl)
        p_lay.addStretch()
        layout.addWidget(self.preview_frame)
        self.update_preview()

        # Scroll area for color categories
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: 1px solid #1e293b; border-radius: 6px; background-color: #0b1118; }")

        self.cat_container = QWidget()
        self.cat_layout = QVBoxLayout(self.cat_container)
        self.cat_layout.setContentsMargins(8, 8, 8, 8)
        self.cat_layout.setSpacing(8)
        scroll.setWidget(self.cat_container)
        layout.addWidget(scroll, stretch=1)

        self.render_categories()

        # Toolbar under categories list
        action_row = QHBoxLayout()
        add_btn = QPushButton("➕ เพิ่มสีและหมวดหมู่ใหม่ (Add New Color)...")
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet(f"background-color: {BG_CARD}; border: 1px solid {ACCENT_BLUE}; color: {ACCENT_BLUE}; font-weight: bold;")
        add_btn.clicked.connect(self.add_new_category)
        action_row.addWidget(add_btn)

        clear_border_btn = QPushButton("⚪ ล้างสีกรอบ (Default / ไม่มีสี)")
        clear_border_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_border_btn.setStyleSheet(f"background-color: {BG_CARD}; border: 1px dashed {BORDER_DEFAULT}; color: {TEXT_MUTED};")
        clear_border_btn.clicked.connect(lambda: self.select_color(None))
        action_row.addWidget(clear_border_btn)
        action_row.addStretch()
        layout.addLayout(action_row)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        apply_btn = QPushButton("✔ บันทึก & นำสีไปใช้ (Apply)")
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setStyleSheet(f"background-color: {ACCENT_GREEN}; color: white; font-weight: bold; padding: 7px 18px;")
        apply_btn.clicked.connect(self.save_and_apply)
        btn_row.addWidget(apply_btn)

        layout.addLayout(btn_row)

    def render_categories(self):
        # Clear layout
        while self.cat_layout.count() > 0:
            item = self.cat_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.category_inputs.clear()

        for idx, cat in enumerate(self.categories):
            row = QFrame()
            row.setStyleSheet(f"""
                QFrame {{
                    background-color: {BG_PANEL};
                    border: 1px solid {BORDER_DEFAULT};
                    border-radius: 6px;
                }}
            """)
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(8, 6, 8, 6)
            r_lay.setSpacing(8)

            color_hex = cat.get("color", "#ef4444")

            # Swatch Button (click to pick a different color)
            swatch = QPushButton()
            swatch.setFixedSize(28, 28)
            swatch.setCursor(Qt.CursorShape.PointingHandCursor)
            swatch.setStyleSheet(f"background-color: {color_hex}; border: 2px solid white; border-radius: 4px;")
            swatch.setToolTip("คลิกเพื่อเปลี่ยนโค้ดสีนี้")
            swatch.clicked.connect(lambda _, c_idx=idx: self.change_cat_color(c_idx))
            r_lay.addWidget(swatch)

            # Editable Category Name
            name_input = QLineEdit(cat.get("name", ""))
            name_input.setPlaceholderText("พิมพ์ชื่อหมวดหมู่สำหรับสีนี้...")
            r_lay.addWidget(name_input, stretch=1)
            self.category_inputs.append((idx, name_input))

            # Select button
            sel_btn = QPushButton("เลือกสีนี้")
            sel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            is_cur = (self.selected_color and self.selected_color.lower() == color_hex.lower())
            if is_cur:
                sel_btn.setText("✔ ใช้งานสีนี้")
                sel_btn.setStyleSheet(f"background-color: {color_hex}; color: #000; font-weight: bold; border-radius: 4px; padding: 5px 12px;")
            else:
                sel_btn.setStyleSheet(f"background-color: {BG_CARD}; border: 1px solid {color_hex}; color: {color_hex}; font-weight: bold; border-radius: 4px; padding: 5px 12px;")
            sel_btn.clicked.connect(lambda _, c=color_hex: self.select_color(c))
            r_lay.addWidget(sel_btn)

            # Delete button
            del_btn = QPushButton("✕")
            del_btn.setFixedSize(26, 26)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet("background-color: transparent; border: 1px solid #475569; color: #94a3b8; font-weight: bold; border-radius: 4px;")
            del_btn.setToolTip("ลบสีนี้")
            del_btn.clicked.connect(lambda _, c_idx=idx: self.delete_category(c_idx))
            r_lay.addWidget(del_btn)

            self.cat_layout.addWidget(row)

        self.cat_layout.addStretch()

    def sync_inputs_to_categories(self):
        for idx, input_widget in self.category_inputs:
            if idx < len(self.categories):
                text = input_widget.text().strip()
                self.categories[idx]["name"] = text if text else self.categories[idx]["color"]

    def select_color(self, color_hex: Optional[str]):
        self.sync_inputs_to_categories()
        self.selected_color = color_hex
        self.update_preview()
        self.render_categories()

    def change_cat_color(self, idx: int):
        self.sync_inputs_to_categories()
        old_color = self.categories[idx].get("color", "#ef4444")
        chosen = QColorDialog.getColor(QColor(old_color), self, "Select Color")
        if chosen.isValid():
            new_hex = chosen.name()
            self.categories[idx]["color"] = new_hex
            if self.selected_color and self.selected_color.lower() == old_color.lower():
                self.selected_color = new_hex
            self.update_preview()
            self.render_categories()

    def add_new_category(self):
        self.sync_inputs_to_categories()
        chosen = QColorDialog.getColor(QColor("#06b6d4"), self, "Pick New Category Color")
        if chosen.isValid():
            new_hex = chosen.name()
            self.categories.append({"color": new_hex, "name": "หมวดหมู่ใหม่"})
            self.selected_color = new_hex
            self.update_preview()
            self.render_categories()

    def delete_category(self, idx: int):
        self.sync_inputs_to_categories()
        if 0 <= idx < len(self.categories):
            del self.categories[idx]
            self.render_categories()

    def save_and_apply(self):
        self.sync_inputs_to_categories()
        if self.db:
            self.db.set_border_categories(self.categories)
        self.accept()

    def update_preview(self):
        if self.selected_color:
            self.preview_frame.setStyleSheet(f"""
                QFrame {{
                    background-color: {BG_PANEL};
                    border: 3px solid {self.selected_color};
                    border-radius: 8px;
                }}
            """)
            cat_name = ""
            for c in self.categories:
                if c.get("color", "").lower() == self.selected_color.lower():
                    cat_name = f" ({c.get('name')})"
                    break
            self.preview_lbl.setText(f"สีกรอบที่เลือก: <span style='color: {self.selected_color}; font-weight: bold;'>{self.selected_color}{cat_name}</span>")
        else:
            self.preview_frame.setStyleSheet(f"""
                QFrame {{
                    background-color: {BG_PANEL};
                    border: 2px solid {BORDER_DEFAULT};
                    border-radius: 8px;
                }}
            """)
            self.preview_lbl.setText("สีกรอบที่เลือก: <span style='color: {TEXT_MUTED};'>Default (ไม่มีสีไฮไลท์)</span>")


class ChangeExeDialog(QDialog):
    """
    Dialog allowing user to:
    1. See current target / executable path.
    2. Pick from all runnable files (.exe, .bat, .cmd, .lnk) detected in the game directory.
    3. Manually browse for any file or script on disk.
    """
    def __init__(self, game: Dict, parent=None):
        super().__init__(parent)
        self.game = game
        self.selected_exe: Optional[str] = None

        self.setWindowTitle(f"Change Executable / Script - {game['name']}")
        self.setMinimumSize(680, 520)
        self.setStyleSheet(f"""
            QDialog {{ background-color: {BG_MAIN}; color: {TEXT_PRIMARY}; }}
            QLabel {{ color: {TEXT_PRIMARY}; }}
            QPushButton {{
                border-radius: 6px;
                padding: 8px 14px;
                font-weight: bold;
                font-size: 12px;
            }}
            QScrollArea {{ border: none; background: transparent; }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        # Header Title
        hdr = QLabel(f"🎯 Select Target / Executable for '{game['name']}'")
        hdr.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {TEXT_PRIMARY};")
        layout.addWidget(hdr)

        # Current Executable Display Box
        curr_box = QFrame()
        curr_box.setStyleSheet(f"""
            QFrame {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 10px;
            }}
        """)
        curr_lay = QVBoxLayout(curr_box)
        curr_lay.setContentsMargins(8, 8, 8, 8)
        curr_lay.setSpacing(4)

        curr_title = QLabel("Current Target / Executable Path (.exe, .bat, etc.):")
        curr_title.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; font-weight: bold;")
        curr_lay.addWidget(curr_title)

        self.curr_path_lbl = QLabel(game.get("exe_path", "None"))
        self.curr_path_lbl.setWordWrap(True)
        self.curr_path_lbl.setStyleSheet(f"color: {ACCENT_BLUE}; font-size: 12px; font-family: Consolas, monospace;")
        curr_lay.addWidget(self.curr_path_lbl)
        layout.addWidget(curr_box)

        # Manual Browse Button
        browse_row = QHBoxLayout()
        browse_btn = QPushButton("📂 เลือกไฟล์สำหรับรันเอง (Browse .exe, .bat, All Files)...")
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {ACCENT_BLUE};
                color: #091320;
                font-size: 13px;
                font-weight: bold;
                padding: 9px 16px;
            }}
            QPushButton:hover {{ background-color: #7dd3fc; }}
        """)
        browse_btn.clicked.connect(self.browse_manual)
        browse_row.addWidget(browse_btn)
        browse_row.addStretch()
        layout.addLayout(browse_row)

        # Auto-detected files section
        folder = game.get("folder_path") or os.path.dirname(game.get("exe_path", ""))
        detected_exes = self.find_folder_executables(folder)

        sec_lbl = QLabel(f"Or select from runnable files found in this game folder ({len(detected_exes)} found):")
        sec_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; font-weight: bold; margin-top: 4px;")
        layout.addWidget(sec_lbl)

        # Scroll area for exe list
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self.list_layout = QVBoxLayout(container)
        self.list_layout.setSpacing(8)
        self.list_layout.setContentsMargins(0, 0, 0, 0)

        if not detected_exes:
            empty_lbl = QLabel("No executable or script files found in this game folder.\nPlease use 'Browse...' button above to locate the game's launcher file.")
            empty_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; padding: 10px;")
            self.list_layout.addWidget(empty_lbl)
        else:
            for item in detected_exes:
                row_card = self.create_exe_item(item)
                self.list_layout.addWidget(row_card)

        self.list_layout.addStretch()
        scroll.setWidget(container)
        layout.addWidget(scroll)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton("Cancel")
        close_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY};")
        close_btn.clicked.connect(self.reject)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def find_folder_executables(self, folder_path: str) -> List[Dict]:
        results = []
        if not folder_path or not os.path.exists(folder_path):
            return results

        current_exe = os.path.normpath(self.game.get("exe_path", "")).lower()
        RUNNABLE_EXTS = ('.exe', '.bat', '.cmd', '.lnk', '.url', '.vbs', '.ps1')

        for root, dirs, files in os.walk(folder_path):
            rel_depth = os.path.relpath(root, folder_path).count(os.sep)
            if rel_depth > 3:
                dirs.clear()
                continue
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in RUNNABLE_EXTS:
                    full_path = os.path.join(root, f)
                    is_current = os.path.normpath(full_path).lower() == current_exe
                    rel_path = os.path.relpath(full_path, folder_path)
                    try:
                        size_mb = os.path.getsize(full_path) / (1024 * 1024)
                    except OSError:
                        size_mb = 0

                    results.append({
                        "name": f,
                        "full_path": full_path,
                        "rel_path": rel_path,
                        "size_mb": size_mb,
                        "ext": ext,
                        "is_current": is_current
                    })

        # Sort: current at top, then batch/cmd/exe sorted by size
        results.sort(key=lambda x: (not x["is_current"], -x["size_mb"]))
        return results

    def create_exe_item(self, item: Dict) -> QWidget:
        w = QFrame()
        is_cur = item["is_current"]
        w.setStyleSheet(f"""
            QFrame {{
                background-color: {BG_PANEL};
                border: 1px solid {'#10b981' if is_cur else BORDER_DEFAULT};
                border-radius: 6px;
                padding: 6px;
            }}
            QFrame:hover {{
                border-color: {BORDER_HOVER};
                background-color: {BG_CARD};
            }}
        """)
        hlay = QHBoxLayout(w)
        hlay.setContentsMargins(10, 8, 10, 8)
        hlay.setSpacing(10)

        ext = item.get("ext", "").lower()
        if ext in ('.bat', '.cmd'):
            badge_icon = "📜"
            type_tag = "[BATCH]"
            tag_color = "#f59e0b"
        elif ext == '.lnk':
            badge_icon = "🔗"
            type_tag = "[SHORTCUT]"
            tag_color = "#38bdf8"
        elif ext in ('.vbs', '.ps1'):
            badge_icon = "⚡"
            type_tag = "[SCRIPT]"
            tag_color = "#a855f7"
        else:
            badge_icon = "▶"
            type_tag = "[EXE]"
            tag_color = "#10b981"

        icon_lbl = QLabel(badge_icon if not is_cur else "▶")
        icon_lbl.setStyleSheet(f"font-size: 16px; color: {'#10b981' if is_cur else tag_color};")
        hlay.addWidget(icon_lbl)

        info_lay = QVBoxLayout()
        info_lay.setSpacing(2)

        name_lbl = QLabel(f"{item['name']}  <span style='color: {tag_color}; font-size: 11px; font-weight: bold;'>{type_tag}</span>")
        name_lbl.setStyleSheet(f"font-weight: bold; font-size: 13px; color: {TEXT_PRIMARY};")
        info_lay.addWidget(name_lbl)

        sub_text = f"Path: {item['rel_path']}  |  Size: {item['size_mb']:.1f} MB"
        if is_cur:
            sub_text += "  [Currently Active]"
        sub_lbl = QLabel(sub_text)
        sub_lbl.setStyleSheet(f"color: {'#10b981' if is_cur else TEXT_MUTED}; font-size: 11px;")
        info_lay.addWidget(sub_lbl)
        hlay.addLayout(info_lay)

        hlay.addStretch()

        if not is_cur:
            sel_btn = QPushButton("Select This File")
            sel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            sel_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {ACCENT_GREEN};
                    color: white;
                    font-weight: bold;
                    border-radius: 4px;
                    padding: 6px 12px;
                    font-size: 11px;
                }}
                QPushButton:hover {{ background-color: {ACCENT_GREEN_HOVER}; }}
            """)
            sel_btn.clicked.connect(lambda _, p=item["full_path"]: self.apply_selection(p))
            hlay.addWidget(sel_btn)
        else:
            cur_tag = QLabel("Active")
            cur_tag.setStyleSheet("color: #10b981; font-weight: bold; font-size: 12px; padding-right: 8px;")
            hlay.addWidget(cur_tag)

        return w

    def browse_manual(self):
        start_dir = self.game.get("folder_path") or os.path.dirname(self.game.get("exe_path", ""))
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "เลือกไฟล์สำหรับรัน (Select Target Executable / Script)",
            start_dir,
            "All Supported Files (*.exe *.bat *.cmd *.lnk *.url *.vbs *.ps1);;Batch Files (*.bat *.cmd);;Executables (*.exe);;Shortcuts (*.lnk);;All Files (*.*)"
        )
        if file_path:
            self.apply_selection(file_path)

    def apply_selection(self, exe_path: str):
        self.selected_exe = exe_path
        self.accept()


class GameDetailDialog(QDialog):
    """
    Comprehensive Game Detail View:
    - Large 600x900 poster
    - Big PLAY button
    - Description summary from Steam
    - 3-4 Screenshot thumbnails with full-size viewer
    - Rename with auto-refetch
    - Attach Steam Link / AppID
    """
    def __init__(self, game: Dict, db: LibraryDB, on_update_callback, on_play_callback, parent=None):
        super().__init__(parent)
        self.game = game
        self.db = db
        self.on_update_callback = on_update_callback
        self.on_play_callback = on_play_callback

        self.setWindowTitle(game["name"])
        self.setMinimumSize(850, 600)
        self.setStyleSheet(f"""
            QDialog {{ background-color: {BG_MAIN}; color: {TEXT_PRIMARY}; }}
            QLabel {{ color: {TEXT_PRIMARY}; }}
            QPushButton {{
                border-radius: 6px;
                padding: 8px 14px;
                font-weight: bold;
                font-size: 12px;
            }}
            QScrollArea {{ border: none; background: transparent; }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(24)

        # ---------------- Left Column (Poster & Actions) ----------------
        left_col = QVBoxLayout()
        left_col.setSpacing(12)

        self.poster_label = QLabel()
        self.poster_label.setFixedSize(220, 330)
        self.poster_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.update_poster_border()
        left_col.addWidget(self.poster_label)

        is_sw = bool(self.game.get("is_software") or self.game.get("item_type") == "software" or get_game_platform(self.game) == "software")
        self.is_sw = is_sw

        has_valid_exe = bool(self.game.get("exe_path") and os.path.exists(self.game.get("exe_path")))
        is_installed = bool(self.game.get("is_installed", True)) or has_valid_exe
        is_steam = is_steam_game(self.game)
        has_steam_appid = bool(self.game.get("appid")) and is_steam
        if not is_installed and is_steam:
            play_btn = QPushButton("📥 INSTALL VIA STEAM")
            play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            play_btn.setFixedHeight(44)
            play_btn.setStyleSheet("""
                QPushButton {
                    background-color: #0284c7;
                    color: white;
                    font-size: 15px;
                    font-weight: bold;
                    border-radius: 6px;
                }
                QPushButton:hover { background-color: #0369a1; }
            """)
            play_btn.clicked.connect(self.launch_game)
            left_col.addWidget(play_btn)
        else:
            if is_steam and has_steam_appid and not is_sw:
                play_btn = QPushButton("PLAY VIA STEAM")
                play_btn.setIcon(get_platform_icon("steam"))
                play_btn.setIconSize(QtCore.QSize(18, 18))
            else:
                btn_text = "▶ START PROGRAM" if is_sw else "▶ PLAY GAME"
                play_btn = QPushButton(btn_text)
            play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            play_btn.setFixedHeight(44)
            play_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {ACCENT_GREEN};
                    color: white;
                    font-size: 15px;
                    font-weight: bold;
                    border-radius: 6px;
                }}
                QPushButton:hover {{ background-color: {ACCENT_GREEN_HOVER}; }}
            """)
            play_btn.clicked.connect(self.launch_game)
            left_col.addWidget(play_btn)

            if is_steam and has_steam_appid and not is_sw:
                direct_exe_btn = QPushButton("🎯 Launch .exe Directly")
                direct_exe_btn.setToolTip("เปิดไฟล์ .exe ตัวเกมตรง ๆ โดยไม่ผ่าน Steam client")
                direct_exe_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                direct_exe_btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: {BG_PANEL};
                        border: 1px solid {BORDER_DEFAULT};
                        color: {TEXT_MUTED};
                        font-size: 11px;
                        font-weight: bold;
                        border-radius: 4px;
                        padding: 6px;
                    }}
                    QPushButton:hover {{
                        background-color: {BG_CARD_HOVER};
                        color: {TEXT_PRIMARY};
                    }}
                """)
                direct_exe_btn.clicked.connect(self.launch_game_direct)
                left_col.addWidget(direct_exe_btn)

        # Action Buttons
        upload_cover_btn = QPushButton("🖼 Upload Custom Image")
        upload_cover_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY};")
        upload_cover_btn.clicked.connect(self.upload_cover)
        left_col.addWidget(upload_cover_btn)

        search_cover_btn = QPushButton("🔍 Search Cover / Link")
        search_cover_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {ACCENT_BLUE};")
        search_cover_btn.clicked.connect(self.search_online_cover)
        left_col.addWidget(search_cover_btn)

        border_color_btn = QPushButton("🎨 Set Border Color (สีกรอบ)")
        border_color_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY};")
        border_color_btn.clicked.connect(self.choose_border_color)
        left_col.addWidget(border_color_btn)

        if is_installed and not google_play.is_google_play_game(self.game):
            open_folder_btn = QPushButton("📂 Open Program Folder" if is_sw else "📂 Open Game Folder")
            open_folder_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY};")
            open_folder_btn.clicked.connect(self.open_folder)
            left_col.addWidget(open_folder_btn)

        left_col.addStretch()
        layout.addLayout(left_col)

        # ---------------- Right Column (Info, Description, Screenshots) ----------------
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_container = QWidget()
        right_lay = QVBoxLayout(right_container)
        right_lay.setContentsMargins(4, 0, 10, 0)
        right_lay.setSpacing(14)

        # Header Title row
        title_row = QHBoxLayout()
        self.title_lbl = QLabel(game["name"])
        self.title_lbl.setStyleSheet(f"font-size: 22px; font-weight: 800; color: {TEXT_PRIMARY};")
        self.title_lbl.setWordWrap(True)
        title_row.addWidget(self.title_lbl)

        # Favorite Toggle Button
        self.fav_btn = QPushButton()
        self.fav_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_detail_fav_btn()
        self.fav_btn.clicked.connect(self.toggle_favorite)
        title_row.addWidget(self.fav_btn)

        rename_btn = QPushButton("✏ Rename")
        rename_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY}; padding: 6px 10px;")
        rename_btn.clicked.connect(self.rename_game)
        title_row.addWidget(rename_btn)
        right_lay.addLayout(title_row)

        # Steam & Refresh Toolbar
        tool_row = QHBoxLayout()
        self.refresh_btn = QPushButton("🔄 Refresh Info from Steam")
        self.refresh_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {ACCENT_BLUE};")
        self.refresh_btn.clicked.connect(self.refresh_from_steam)
        tool_row.addWidget(self.refresh_btn)

        self.attach_link_btn = QPushButton("🔗 Attach Steam Store Link")
        self.attach_link_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_PRIMARY};")
        self.attach_link_btn.clicked.connect(self.attach_steam_link)
        tool_row.addWidget(self.attach_link_btn)

        self.steam_web_btn = QPushButton("🌐 View on Steam")
        self.steam_web_btn.setStyleSheet(f"background-color: {BG_PANEL}; border: 1px solid {BORDER_DEFAULT}; color: {TEXT_MUTED};")
        self.steam_web_btn.clicked.connect(self.open_steam_in_browser)
        tool_row.addWidget(self.steam_web_btn)

        tool_row.addStretch()
        right_lay.addLayout(tool_row)

        # Metadata Card
        meta_frame = QFrame()
        meta_frame.setStyleSheet(f"""
            QFrame {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 8px;
                padding: 8px;
            }}
        """)
        meta_lay = QVBoxLayout(meta_frame)
        meta_lay.setSpacing(6)

        self.genres_lbl = QLabel(f"<b>Genres:</b> {game.get('genres') or 'N/A'}")
        self.genres_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        meta_lay.addWidget(self.genres_lbl)

        self.release_lbl = QLabel(f"<b>Release Date:</b> {game.get('release_date') or 'N/A'}")
        self.release_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        meta_lay.addWidget(self.release_lbl)

        self.dev_lbl = QLabel(f"<b>Developer:</b> {game.get('developers') or 'N/A'}")
        self.dev_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        meta_lay.addWidget(self.dev_lbl)

        # Executable Row with Change Button (Installed) or Status Hint (Uninstalled)
        if is_installed:
            exe_box = QHBoxLayout()
            exe_name = google_play.get_package(game.get('exe_path')) or os.path.basename(game.get('exe_path') or '')
            self.exe_lbl = QLabel(f"<b>Target:</b> <span style='color: {ACCENT_BLUE}; font-family: Consolas, monospace;'>{exe_name}</span> &nbsp;&nbsp;|&nbsp;&nbsp; <b>Plays:</b> {game.get('play_count', 0)}")
            self.exe_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
            exe_box.addWidget(self.exe_lbl)

            change_exe_btn = QPushButton("🎯 Change Target (.exe/.bat)")
            change_exe_btn.setToolTip("เปลี่ยนไฟล์สำหรับรันเกม เช่น .exe, .bat หรือไฟล์สคริปต์อื่น ๆ")
            change_exe_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            change_exe_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {BG_CARD};
                    border: 1px solid {BORDER_DEFAULT};
                    border-radius: 4px;
                    color: {ACCENT_BLUE};
                    padding: 4px 10px;
                    font-size: 11px;
                    font-weight: bold;
                }}
                QPushButton:hover {{
                    background-color: {BG_CARD_HOVER};
                    border-color: {BORDER_HOVER};
                }}
            """)
            change_exe_btn.clicked.connect(self.change_executable)
            exe_box.addWidget(change_exe_btn)
            exe_box.addStretch()
            meta_lay.addLayout(exe_box)
        else:
            status_box = QHBoxLayout()
            self.status_lbl = QLabel("<b>Status:</b> <span style='color: #38bdf8; font-weight: bold;'>☁️ อยู่ในคลัง Steam (ยังไม่ได้ดาวน์โหลดลงเครื่อง)</span> &nbsp;&nbsp;·&nbsp;&nbsp; กดปุ่ม <i>INSTALL VIA STEAM</i> ด้านซ้ายเพื่อติดตั้ง")
            self.status_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; font-family: 'Segoe UI', 'Leelawadee UI', sans-serif;")
            status_box.addWidget(self.status_lbl)
            status_box.addStretch()
            meta_lay.addLayout(status_box)

        # Steam Launch Options row if game is actually a Steam game
        if is_steam and self.game.get("appid"):
            try:
                import steam_sync
                steam_opts = steam_sync.get_steam_launch_options(self.game["appid"])
                if steam_opts:
                    opt_box = QHBoxLayout()
                    opt_lbl = QLabel(f"<b>Steam Launch Options:</b> <span style='color: #38bdf8; font-family: Consolas, monospace;'>{steam_opts}</span>")
                    opt_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
                    opt_lbl.setWordWrap(True)
                    opt_box.addWidget(opt_lbl)
                    opt_box.addStretch()
                    meta_lay.addLayout(opt_box)
            except Exception:
                pass

        # Platform Selector Row
        plat_box = QHBoxLayout()
        plat_lbl = QLabel("<b>Platform / Store:</b>")
        plat_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
        plat_box.addWidget(plat_lbl)

        self.plat_combo = QComboBox()
        self.plat_combo.setStyleSheet(f"""
            QComboBox {{
                background-color: {BG_CARD};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 4px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: bold;
            }}
            QComboBox QAbstractItemView {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                selection-background-color: {BG_CARD_HOVER};
            }}
        """)
        self.plat_combo.addItem("🔄 Auto-detect (ตรวจจับอัตโนมัติ)", "auto")
        self.plat_combo.addItem(get_platform_icon("steam"), "Steam", "steam")
        self.plat_combo.addItem(get_platform_icon("epic"), "Epic Games", "epic")
        self.plat_combo.addItem(get_platform_icon("ubisoft"), "Ubisoft", "ubisoft")
        self.plat_combo.addItem(get_platform_icon("gog"), "GOG Galaxy", "gog")
        self.plat_combo.addItem(get_platform_icon("ea"), "EA App", "ea")
        self.plat_combo.addItem(get_platform_icon("android"), "Android (BlueStacks)", "bluestacks")
        self.plat_combo.addItem(get_platform_icon("googleplay"), "Google Play Games", "googleplay")
        self.plat_combo.addItem("📁 Local / Standalone PC", "local")

        curr_p = self.game.get("platform") or "auto"
        idx = self.plat_combo.findData(curr_p)
        if idx >= 0:
            self.plat_combo.setCurrentIndex(idx)

        self.plat_combo.currentIndexChanged.connect(self.on_platform_changed)
        plat_box.addWidget(self.plat_combo)
        plat_box.addStretch()
        meta_lay.addLayout(plat_box)

        right_lay.addWidget(meta_frame)

        # Description Section
        desc_hdr = QLabel("About The Program" if getattr(self, 'is_sw', False) else "About The Game")
        desc_hdr.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {TEXT_PRIMARY};")
        right_lay.addWidget(desc_hdr)

        self.desc_text = QLabel()
        self.desc_text.setWordWrap(True)
        self.desc_text.setStyleSheet(f"""
            background-color: {BG_PANEL};
            border: 1px solid {BORDER_DEFAULT};
            border-radius: 8px;
            padding: 12px;
            color: {TEXT_PRIMARY};
            font-size: 13px;
            line-height: 1.4;
        """)
        self.update_description_display()
        right_lay.addWidget(self.desc_text)

        # Screenshots Section
        ss_hdr = QLabel("Screenshots")
        ss_hdr.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {TEXT_PRIMARY}; margin-top: 6px;")
        right_lay.addWidget(ss_hdr)

        self.ss_layout = QHBoxLayout()
        self.ss_layout.setSpacing(8)
        self.update_screenshots_display()
        right_lay.addLayout(self.ss_layout)

        right_lay.addStretch()
        right_scroll.setWidget(right_container)
        layout.addWidget(right_scroll)

        self.update_poster()

    def update_poster(self):
        is_installed = bool(self.game.get("is_installed", True))
        cover_path = self.game.get("cover_path")
        if cover_path and os.path.exists(cover_path):
            pix = QPixmap(cover_path)
            if not pix.isNull():
                if not is_installed:
                    img = pix.toImage().convertToFormat(QImage.Format.Format_Grayscale8)
                    pix = QPixmap.fromImage(img)
                self.poster_label.setPixmap(
                    pix.scaled(220, 330, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
                )
                self.poster_label.setText("")
                return

        self.poster_label.setPixmap(QPixmap())
        if not is_installed:
            self.poster_label.setText(f"☁️\n{self.game['name']}")
        else:
            is_sw = getattr(self, 'is_sw', False)
            self.poster_label.setText(f"💻\n{self.game['name']}" if is_sw else f"🎮\n{self.game['name']}")

    def update_description_display(self):
        desc = self.game.get("description") or self.game.get("short_description")
        if desc:
            # Clean any stray HTML tags
            clean_desc = re.sub(r'<[^>]+>', '', desc)
            self.desc_text.setText(clean_desc)
        else:
            if getattr(self, 'is_sw', False):
                self.desc_text.setText(
                    "No description available yet.\nClick 'Search Cover / Link' to search details or set a custom cover image!"
                )
            else:
                self.desc_text.setText(
                    "No description available yet.\nClick 'Refresh Info from Steam' or 'Attach Steam Store Link' to fetch game details automatically!"
                )

    def update_screenshots_display(self):
        # Clear existing
        for i in reversed(range(self.ss_layout.count())):
            w = self.ss_layout.itemAt(i).widget()
            if w:
                w.setParent(None)

        screenshots = self.game.get("screenshots", [])
        if not screenshots:
            placeholder = QLabel("No screenshots available.")
            placeholder.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px;")
            self.ss_layout.addWidget(placeholder)
            return

        for idx, sc_url in enumerate(screenshots[:4]):
            ss_widget = QLabel()
            ss_widget.setFixedSize(130, 75)
            ss_widget.setCursor(Qt.CursorShape.PointingHandCursor)
            ss_widget.setStyleSheet(f"""
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                background-color: {BG_CARD};
            """)
            ss_widget.setAlignment(Qt.AlignmentFlag.AlignCenter)

            # Check if cached locally
            local_cache = os.path.join(self.db.covers_dir, f"{self.game['id']}_ss_{idx}.jpg")
            if os.path.exists(local_cache):
                pix = QPixmap(local_cache)
                if not pix.isNull():
                    ss_widget.setPixmap(
                        pix.scaled(130, 75, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
                    )
            else:
                ss_widget.setText("Click to View")

            # Click to view full image
            full_url = self.game.get("screenshots_full", [])
            target = full_url[idx] if idx < len(full_url) else sc_url
            ss_widget.mousePressEvent = lambda _, u=target, p=local_cache: self.show_fullscreen_screenshot(p if os.path.exists(p) else u)
            self.ss_layout.addWidget(ss_widget)

    def show_fullscreen_screenshot(self, img_path_or_url: str):
        viewer = ScreenshotViewerDialog(img_path_or_url, self)
        exec_dialog(viewer)

    def launch_game(self):
        self.accept()
        self.on_play_callback(self.game)

    def launch_game_direct(self):
        self.accept()
        self.on_play_callback(self.game, force_direct_exe=True)

    def upload_cover(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Choose Cover Image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if file_path:
            dest = self.game.get("cover_path")
            if not dest:
                dest = os.path.join(self.db.covers_dir, f"{self.game['id']}.jpg")
                self.game["cover_path"] = dest
            if cover_fetcher.save_custom_cover(file_path, dest):
                self.db.update_game(self.game["id"], cover_path=dest)
                self.update_poster()
                self.on_update_callback(self.game["id"])
                QMessageBox.information(self, "Success", "Game cover updated successfully!")

    def search_online_cover(self):
        dest = self.game.get("cover_path")
        if not dest:
            dest = os.path.join(self.db.covers_dir, f"{self.game['id']}.jpg")
            self.game["cover_path"] = dest

        dlg = OnlineCoverDialog(self.game["name"], target_cover_path=dest, db=self.db, parent=self)
        if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
            if dlg.custom_image_applied:
                self.db.update_game(self.game["id"], cover_path=dest)
                self.update_poster()
                self.on_update_callback(self.game["id"])
                QMessageBox.information(self, "Success", "Custom web cover downloaded, resized to 600x900, and applied successfully!")
            elif dlg.selected_appid:
                self.apply_steam_details(dlg.selected_appid, dlg.selected_details)

    def attach_steam_link(self):
        try:
            url, ok = QtWidgets.QInputDialog.getText(
                self, "Attach Link",
                "Paste Steam Store URL, AppID, or Direct Image URL (http/https):"
            )
            if ok and url.strip():
                clean = url.strip()
                appid = cover_fetcher.extract_steam_appid(clean)
                if appid:
                    details = cover_fetcher.get_steam_app_details(appid)
                    self.apply_steam_details(appid, details)
                elif clean.startswith('http://') or clean.startswith('https://'):
                    dest = self.game.get("cover_path") or os.path.join(self.db.covers_dir, f"{self.game['id']}.jpg")
                    self.game["cover_path"] = dest
                    if cover_fetcher.download_and_process_image_url(clean, dest, 600, 900):
                        self.db.update_game(self.game["id"], cover_path=dest)
                        self.update_poster()
                        self.on_update_callback(self.game["id"])
                        QMessageBox.information(self, "Success", "Image downloaded from URL, resized to 600x900, and applied successfully!")
                    else:
                        QMessageBox.warning(self, "Download Failed", "Could not download or open image from the provided URL.")
                else:
                    QMessageBox.warning(self, "Invalid Input", "Please enter a valid Steam Store URL, AppID, or Image URL.")
        except Exception as e:
            print(f"[attach_steam_link] Error: {e}")
            QMessageBox.critical(self, "Error", f"Failed to attach link:\n{e}")

    def refresh_from_steam(self):
        try:
            appid = self.game.get("appid")
            if appid:
                details = cover_fetcher.get_steam_app_details(appid)
                if details:
                    self.apply_steam_details(appid, details)
                    return

            # Search by game name
            details = cover_fetcher.fetch_cover_for_game(self.game["name"], self.game["cover_path"])
            if details and isinstance(details, dict) and details.get("appid"):
                self.apply_steam_details(details["appid"], details)
            else:
                QMessageBox.information(
                    self, "Notice",
                    f"Could not find an exact match for '{self.game['name']}'. Please use 'Search Cover / Link' to pick manually."
                )
        except Exception as e:
            print(f"[refresh_from_steam] Error: {e}")
            QMessageBox.critical(self, "Error", f"Failed to refresh Steam details:\n{e}")

    def apply_steam_details(self, appid: int, details: Optional[Dict]):
        try:
            dest = self.game.get("cover_path")
            if not dest:
                dest = os.path.join(self.db.covers_dir, f"{self.game['id']}.jpg")
                self.game["cover_path"] = dest

            cover_fetcher.download_steam_cover(appid, dest)

            updates = {"appid": appid, "cover_path": dest}
            if details:
                updates["description"] = details.get("short_description", "")
                updates["genres"] = details.get("genres", "")
                updates["release_date"] = details.get("release_date", "")
                updates["developers"] = details.get("developers", "")
                updates["screenshots"] = details.get("screenshots", [])
                updates["screenshots_full"] = details.get("screenshots_full", [])
                updates["steam_url"] = details.get("steam_url", "")

                # Cache screenshot thumbnails locally
                cover_fetcher.cache_game_screenshots(self.game["id"], details.get("screenshots", []), self.db.covers_dir)

            updated_game = self.db.update_game(self.game["id"], **updates)
            if updated_game:
                self.game = updated_game

            self.update_poster()
            self.update_description_display()
            self.update_screenshots_display()
            if hasattr(self, "genres_lbl") and self.genres_lbl:
                self.genres_lbl.setText(f"<b>Genres:</b> {self.game.get('genres') or 'N/A'}")
            if hasattr(self, "release_lbl") and self.release_lbl:
                self.release_lbl.setText(f"<b>Release Date:</b> {self.game.get('release_date') or 'N/A'}")
            if hasattr(self, "dev_lbl") and self.dev_lbl:
                self.dev_lbl.setText(f"<b>Developer:</b> {self.game.get('developers') or 'N/A'}")

            self.on_update_callback(self.game["id"])
            QMessageBox.information(self, "Updated", f"Steam cover, description, and screenshots applied successfully!")
        except Exception as e:
            print(f"[apply_steam_details] Error: {e}")
            QMessageBox.critical(self, "Error", f"Failed to apply Steam details:\n{e}")

    def rename_game(self):
        is_sw = bool(self.game.get("is_software") or self.game.get("item_type") == "software")
        dialog_title = "Rename Software" if is_sw else "Rename Game"
        prompt_label = "Enter new software name:" if is_sw else "Enter new game title:"
        new_name, ok = QtWidgets.QInputDialog.getText(
            self, dialog_title, prompt_label, text=self.game["name"]
        )
        if ok and new_name.strip() and new_name.strip() != self.game["name"]:
            self.game["name"] = new_name.strip()
            self.db.update_game(self.game["id"], name=self.game["name"])
            self.title_lbl.setText(self.game["name"])
            self.setWindowTitle(self.game["name"])
            self.on_update_callback(self.game["id"])

            if not is_sw:
                # Ask user if they want to re-fetch from Steam based on the new name (only for games)
                prompt = QMessageBox.question(
                    self, "Search Cover",
                    f"Would you like to auto-fetch new cover & info from Steam for '{self.game['name']}'?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                if prompt == QMessageBox.StandardButton.Yes:
                    self.refresh_from_steam()

    def open_steam_in_browser(self):
        appid = self.game.get("appid")
        if appid:
            webbrowser.open(f"https://store.steampowered.com/app/{appid}/")
        else:
            clean = urllib.parse.quote(self.game["name"])
            webbrowser.open(f"https://store.steampowered.com/search/?term={clean}")

    def change_executable(self):
        dlg = ChangeExeDialog(self.game, self)
        if exec_dialog(dlg) == QDialog.DialogCode.Accepted and dlg.selected_exe:
            new_exe = dlg.selected_exe
            updates = {"exe_path": new_exe}
            if new_exe.lower().endswith(".lnk"):
                try:
                    import win32com.client
                    shell = win32com.client.Dispatch("WScript.Shell")
                    sc = shell.CreateShortcut(new_exe)
                    target_exe, launch_args, work_dir = sc.TargetPath, sc.Arguments, sc.WorkingDirectory
                    folder = work_dir if work_dir and os.path.exists(work_dir) else os.path.dirname(target_exe)
                    updates["lnk_path"] = new_exe
                    updates["launch_args"] = launch_args
                    if folder:
                        updates["folder_path"] = folder
                except Exception:
                    updates["lnk_path"] = new_exe
            else:
                updates["lnk_path"] = None
                updates["folder_path"] = os.path.dirname(new_exe)

            self.game.update(updates)
            self.db.update_game(self.game["id"], **updates)

            exe_name = os.path.basename(new_exe)
            self.exe_lbl.setText(f"<b>Target:</b> <span style='color: {ACCENT_BLUE}; font-family: Consolas, monospace;'>{exe_name}</span> &nbsp;&nbsp;|&nbsp;&nbsp; <b>Plays:</b> {self.game.get('play_count', 0)}")
            self.on_update_callback(self.game["id"])
            QMessageBox.information(self, "Success", f"Target executable / script updated to:\n{new_exe}")

    def open_folder(self):
        folder = self.game.get("folder_path")
        if folder and os.path.exists(folder):
            os.startfile(folder)
        else:
            exe_dir = os.path.dirname(self.game["exe_path"])
            if os.path.exists(exe_dir):
                os.startfile(exe_dir)

    def update_poster_border(self):
        color = self.game.get("border_color")
        border_css = f"3px solid {color}" if color else f"2px solid {BORDER_DEFAULT}"
        self.poster_label.setStyleSheet(f"""
            background-color: {BG_CARD};
            border: {border_css};
            border-radius: 8px;
        """)

    def on_platform_changed(self):
        new_val = self.plat_combo.currentData()
        plat_override = None if new_val == "auto" else new_val
        self.db.update_game(self.game["id"], platform=plat_override)
        self.game["platform"] = plat_override
        self.update_poster_border()
        self.on_update_callback(self.game["id"])

    def choose_border_color(self):
        dlg = BorderColorDialog(self.game.get("border_color"), game_name=self.game["name"], db=self.db, parent=self)
        if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
            new_color = dlg.selected_color
            self.game["border_color"] = new_color
            self.db.update_game(self.game["id"], border_color=new_color)
            self.update_poster_border()
            self.on_update_callback(self.game["id"])

    def update_detail_fav_btn(self):
        if self.game.get("is_favorite"):
            self.fav_btn.setText("★ Favorited")
            self.fav_btn.setStyleSheet("""
                background-color: #854d0e;
                color: #fef08a;
                border: 1px solid #ca8a04;
                padding: 6px 12px;
                font-weight: bold;
                border-radius: 6px;
            """)
        else:
            self.fav_btn.setText("☆ Favorite")
            self.fav_btn.setStyleSheet(f"""
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                color: {TEXT_PRIMARY};
                padding: 6px 12px;
                border-radius: 6px;
            """)

    def toggle_favorite(self):
        new_val = self.db.toggle_favorite(self.game["id"])
        self.game["is_favorite"] = new_val
        self.update_detail_fav_btn()
        if self.on_update_callback:
            self.on_update_callback(self.game["id"])


class LibrarySectionHeader(QFrame):
    """
    Polished Section Divider Header for GameVault.
    Separates Installed Games and Uninstalled Steam Library Games with clean typography and badges.
    """
    toggled = pyqtSignal()

    def __init__(self, title: str, subtitle: str, count: int, is_installed: bool, is_collapsible: bool = False, is_collapsed: bool = False, parent=None):
        super().__init__(parent)
        self.is_collapsible = is_collapsible
        self.is_collapsed = is_collapsed
        self.setObjectName("LibrarySectionHeader")
        top_margin = 12 if not is_installed else 2
        bottom_margin = 4
        self.setFixedHeight(48 if is_installed else 58)

        if is_collapsible:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip("คลิกเพื่อย่อ/ขยายส่วนนี้ (Click to collapse/expand)")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 4, 14, 4)
        layout.setSpacing(10)

        if is_installed:
            accent_border = "rgba(16, 185, 129, 0.35)"
            icon_bg = "#059669"
            icon_symbol = "▶"
            badge_bg = "#064e3b"
            badge_fg = "#34d399"
            badge_border = "#059669"
            badge_text = f"{count} เกมพร้อมเล่น"
        else:
            accent_border = "rgba(56, 189, 248, 0.35)"
            icon_bg = "#0369a1"
            icon_symbol = "☁️"
            badge_bg = "#0c2135"
            badge_fg = "#38bdf8"
            badge_border = "#0284c7"
            badge_text = f"{count} เกมในคลัง Steam"

        self.setStyleSheet(f"""
            QFrame#LibrarySectionHeader {{
                background-color: #0c1424;
                border: 1px solid {accent_border};
                border-radius: 8px;
                margin-top: {top_margin}px;
                margin-bottom: {bottom_margin}px;
            }}
            QFrame#LibrarySectionHeader:hover {{
                background-color: #101c33;
                border: 1px solid {accent_border};
                margin-top: {top_margin}px;
                margin-bottom: {bottom_margin}px;
            }}
        """)

        # Collapse Arrow if collapsible
        if is_collapsible:
            arrow_char = "▶" if is_collapsed else "▼"
            self.arrow_lbl = QLabel(arrow_char)
            self.arrow_lbl.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: bold;")
            layout.addWidget(self.arrow_lbl)

        # Icon Pill
        icon_lbl = QLabel(icon_symbol)
        icon_lbl.setFixedSize(26, 26)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setStyleSheet(f"""
            background-color: {icon_bg};
            color: #ffffff;
            font-size: 11px;
            font-weight: bold;
            border-radius: 6px;
        """)
        layout.addWidget(icon_lbl)

        # Title Label
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("""
            color: #f8fafc;
            font-size: 13.5px;
            font-weight: 800;
            font-family: 'Segoe UI', 'Leelawadee UI', sans-serif;
        """)
        layout.addWidget(title_lbl)

        # Subtitle Hint Label
        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setStyleSheet("""
                color: #94a3b8;
                font-size: 11.5px;
                font-weight: 500;
                margin-left: 4px;
                font-family: 'Segoe UI', 'Leelawadee UI', sans-serif;
            """)
            layout.addWidget(sub_lbl)

        layout.addStretch()

        # Counter Badge Pill
        count_badge = QLabel(badge_text)
        count_badge.setStyleSheet(f"""
            background-color: {badge_bg};
            color: {badge_fg};
            border: 1px solid {badge_border};
            border-radius: 12px;
            padding: 3px 12px;
            font-size: 11px;
            font-weight: 700;
            font-family: 'Segoe UI', 'Leelawadee UI', sans-serif;
        """)
        layout.addWidget(count_badge)

    def mousePressEvent(self, event):
        if self.is_collapsible and event.button() == Qt.MouseButton.LeftButton:
            self.toggled.emit()
        super().mousePressEvent(event)


class GameCard(QFrame):
    """
    Steam-style Game Poster Card.
    Supports dynamic resizing via set_card_size, Steam visual badge & border, and favorites.
    """
    clicked = pyqtSignal(dict)
    play_requested = pyqtSignal(dict)
    action_requested = pyqtSignal(str, dict)  # action_name, game

    def __init__(self, game: Dict, db=None, card_width: int = 180, parent=None):
        super().__init__(parent)
        self.game = game
        self.db = db
        self.card_width = card_width
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("GameCard")

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(6, 6, 6, 8)
        self.main_layout.setSpacing(4)

        # Image poster container
        self.image_container = QWidget()
        self.img_layout = QVBoxLayout(self.image_container)
        self.img_layout.setContentsMargins(0, 0, 0, 0)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setStyleSheet("border-radius: 6px;")
        self.img_layout.addWidget(self.image_label)

        self.main_layout.addWidget(self.image_container)

        # Badge row: Steam/Local label on left, Favorite Star indicator on right (right-click to toggle)
        self.badge_box = QHBoxLayout()
        self.badge_box.setContentsMargins(2, 0, 2, 0)
        self.badge_box.setSpacing(4)

        self.source_badge = QLabel()
        self.source_badge.setFixedHeight(18)
        self.badge_box.addWidget(self.source_badge)

        self.badge_box.addStretch()

        self.fav_badge = QLabel("⭐")
        self.fav_badge.setFixedHeight(18)
        self.fav_badge.setStyleSheet("font-size: 11px;")
        self.fav_badge.setToolTip("เกมนี้อยู่ในรายการโปรด (คลิกขวาเพื่อจัดการ)")
        self.badge_box.addWidget(self.fav_badge)

        self.main_layout.addLayout(self.badge_box)

        # Game Title Label
        self.title_label = QLabel(game["name"])
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setStyleSheet(f"""
            color: {TEXT_PRIMARY};
            font-size: 13px;
            font-weight: bold;
            padding: 0 4px;
        """)
        self.title_label.setWordWrap(False)
        self.main_layout.addWidget(self.title_label)

        self.theme_colors = None
        self.apply_theme_colors()
        self.update_badges()
        self.set_card_size(card_width)
        self.hide()

    def apply_theme_colors(self, colors: dict = None):
        if not colors:
            theme_mode = self.db.get_setting("theme_mode", "dark") if self.db else "dark"
            colors = {
                "text_primary": "#0f172a" if theme_mode == "light" else "#f8fafc",
                "bg_card": "#ffffff" if theme_mode == "light" else BG_CARD,
                "bg_card_hover": "#f8fafc" if theme_mode == "light" else BG_CARD_HOVER,
                "border_default": "#cbd5e1" if theme_mode == "light" else BORDER_DEFAULT,
                "border_hover": "#94a3b8" if theme_mode == "light" else BORDER_HOVER
            }
        self.theme_colors = colors
        self.title_label.setStyleSheet(f"""
            color: {colors['text_primary']};
            font-size: 13px;
            font-weight: bold;
            padding: 0 4px;
        """)
        self.apply_border_style()

    def update_badges(self):
        is_installed = bool(self.game.get("is_installed", True))
        if not is_installed:
            self.source_badge.setVisible(True)
            self.source_badge.setText("☁️ IN LIBRARY")
            self.source_badge.setStyleSheet("""
                background-color: #0c2135;
                color: #38bdf8;
                border: 1px solid #0284c7;
                border-radius: 4px;
                padding: 1px 6px;
                font-size: 10px;
                font-weight: 800;
            """)
            self.source_badge.setToolTip("เกมนี้อยู่ในคลัง Steam ของคุณ (ยังไม่ได้ดาวน์โหลดลงเครื่อง)")
        else:
            show_source = True
            if self.db:
                show_source = self.db.get_setting("show_source_badges", True)

            if not show_source:
                self.source_badge.setVisible(False)
            else:
                self.source_badge.setVisible(True)
                platform = get_game_platform(self.game)
                meta = PLATFORM_META.get(platform, PLATFORM_META["local"])
                icon_path = get_asset_path(os.path.join("assets", "icons", f"{('android' if platform == 'bluestacks' else platform)}.png"))
                if os.path.exists(icon_path):
                    clean_path = icon_path.replace("\\", "/")
                    self.source_badge.setText(f"<img src='{clean_path}' width='10' height='10'>  {meta['label']}")
                else:
                    self.source_badge.setText(meta["label"])
                self.source_badge.setStyleSheet(f"""
                    background-color: {meta['bg']};
                    color: {meta['text']};
                    border: 1px solid {meta['border']};
                    border-radius: 4px;
                    padding: 1px 6px;
                    font-size: 10px;
                    font-weight: 800;
                """)
                self.source_badge.setToolTip(meta["tip"])

        # Favorite indicator label
        is_fav = bool(self.game.get("is_favorite", False))
        self.fav_badge.setVisible(is_fav)

    def apply_border_style(self):
        colors = getattr(self, 'theme_colors', None)
        if not colors:
            theme_mode = self.db.get_setting("theme_mode", "dark") if self.db else "dark"
            colors = {
                "bg_card": "#ffffff" if theme_mode == "light" else BG_CARD,
                "bg_card_hover": "#f8fafc" if theme_mode == "light" else BG_CARD_HOVER,
                "border_default": "#cbd5e1" if theme_mode == "light" else BORDER_DEFAULT,
                "border_hover": "#94a3b8" if theme_mode == "light" else BORDER_HOVER
            }
        
        is_installed = bool(self.game.get("is_installed", True))
        if not is_installed:
            self.setStyleSheet(f"""
                QFrame#GameCard {{
                    background-color: #090e18;
                    border: 1.5px solid #1e293b;
                    border-radius: 10px;
                }}
                QFrame#GameCard:hover {{
                    background-color: #0f172a;
                    border: 1.5px solid #0284c7;
                }}
            """)
            return

        color = self.game.get("border_color")
        if color:
            self.setStyleSheet(f"""
                QFrame#GameCard {{
                    background-color: {colors['bg_card']};
                    border: 3px solid {color};
                    border-radius: 10px;
                }}
                QFrame#GameCard:hover {{
                    background-color: {colors['bg_card_hover']};
                    border: 3px solid {color};
                }}
            """)
        else:
            platform = get_game_platform(self.game)
            meta = PLATFORM_META.get(platform, PLATFORM_META["local"])
            glow = meta.get("glow")
            if glow:
                self.setStyleSheet(f"""
                    QFrame#GameCard {{
                        background-color: {meta['bg']};
                        border: 2px solid {meta['border']};
                        border-radius: 10px;
                    }}
                    QFrame#GameCard:hover {{
                        background-color: {colors['bg_card_hover']};
                        border: 2px solid {glow};
                    }}
                """)
            else:
                self.setStyleSheet(f"""
                    QFrame#GameCard {{
                        background-color: {colors['bg_card']};
                        border: 2px solid {colors['border_default']};
                        border-radius: 10px;
                    }}
                    QFrame#GameCard:hover {{
                        background-color: {colors['bg_card_hover']};
                        border: 2px solid {colors['border_hover']};
                    }}
                """)

    def set_card_size(self, width: int):
        self.card_width = width
        # Poster aspect ratio is 2:3
        poster_height = int(width * 1.5)
        card_height = poster_height + 56

        self.setFixedSize(width, card_height)
        self.image_container.setFixedHeight(poster_height)

        # Truncate title
        metrics = self.title_label.fontMetrics()
        elided = metrics.elidedText(self.game["name"], Qt.TextElideMode.ElideRight, width - 15)
        self.title_label.setText(elided)

        self.refresh_cover()

    def refresh_cover(self):
        is_installed = bool(self.game.get("is_installed", True))
        is_sw = bool(self.game.get("is_software") or self.game.get("item_type") == "software")
        poster_height = int(self.card_width * 1.5)
        poster_width = self.card_width - 12

        if is_sw:
            sw_mode = self.db.get_setting("software_display_mode", "icon") if self.db else "icon"
            if sw_mode == "icon":
                icon_dim = max(56, min(180, int(self.card_width * 0.62)))
                pix = get_executable_icon(
                    self.game.get("exe_path", ""),
                    self.game.get("lnk_path", ""),
                    target_size=icon_dim
                )
                if not pix.isNull():
                    self.image_label.setPixmap(pix)
                    self.image_label.setText("")
                    self.image_label.setStyleSheet("""
                        background-color: #0f172a;
                        border: 1px solid #1e293b;
                        border-radius: 8px;
                    """)
                    return
                else:
                    self.image_label.setPixmap(QPixmap())
                    self.image_label.setText(f"💻\n{self.game['name']}")
                    self.image_label.setStyleSheet(f"""
                        background-color: #0f172a;
                        color: #818cf8;
                        font-size: 11px;
                        font-weight: bold;
                        border-radius: 8px;
                        padding: 6px;
                    """)
                    return

        cover_path = self.game.get("cover_path")
        if cover_path:
            pix = get_cached_cover_pixmap(cover_path, poster_width, poster_height, is_grayscale=(not is_installed))
            if pix and not pix.isNull():
                self.image_label.setPixmap(pix)
                self.image_label.setText("")
                self.image_label.setStyleSheet("border-radius: 6px;")
                return

        # Sleek placeholder
        if not is_installed:
            self.image_label.setPixmap(QPixmap())
            self.image_label.setText(f"☁️\n{self.game['name']}")
            self.image_label.setStyleSheet(f"""
                background-color: #090e18;
                color: #64748b;
                font-size: 11px;
                font-weight: bold;
                border-radius: 6px;
                padding: 6px;
            """)
            return

        icon_sym = "💻" if is_sw else "🎮"
        self.image_label.setPixmap(QPixmap())
        self.image_label.setText(f"{icon_sym}\n{self.game['name']}")
        self.image_label.setStyleSheet(f"""
            background-color: #121820;
            color: {TEXT_MUTED};
            font-size: 11px;
            font-weight: bold;
            border-radius: 6px;
            padding: 6px;
        """)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.game)
        elif event.button() == Qt.MouseButton.RightButton:
            self.show_context_menu(event.globalPosition().toPoint())

    def show_context_menu(self, pos: QPoint):
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 4px;
            }}
            QMenu::item {{
                padding: 8px 24px;
                border-radius: 4px;
            }}
            QMenu::item:selected {{
                background-color: {BG_CARD_HOVER};
                color: {ACCENT_BLUE};
            }}
        """)

        has_valid_exe = bool(self.game.get("exe_path") and os.path.exists(self.game.get("exe_path")))
        is_installed = bool(self.game.get("is_installed", True)) or has_valid_exe
        is_sw = bool(self.game.get("is_software") or self.game.get("item_type") == "software" or get_game_platform(self.game) == "software")
        is_steam = is_steam_game(self.game)
        has_steam_appid = bool(self.game.get("appid")) and is_steam

        act_play_direct = None
        if not is_installed and is_steam:
            act_play = menu.addAction("📥 ติดตั้งเกมผ่าน Steam (Install)")
        else:
            if is_steam and has_steam_appid and not is_sw:
                act_play = menu.addAction("▶ Play via Steam (เปิดผ่าน Steam)")
                act_play_direct = menu.addAction("🎯 Launch .exe Directly (เปิดไฟล์ตรง)")
            else:
                act_play = menu.addAction("▶ เปิดโปรแกรม (Start)" if is_sw else "▶ Play Game")
        act_play.triggered.connect(lambda: self.play_requested.emit(self.game))
        if act_play_direct:
            act_play_direct.triggered.connect(lambda: self.action_requested.emit("launch_direct_exe", self.game))
        menu.addSeparator()

        # Toggle between Game and Software
        if is_sw:
            act_toggle_type = menu.addAction("🎮 เปลี่ยนเป็นหมวด Game")
        else:
            act_toggle_type = menu.addAction("💻 เปลี่ยนเป็นหมวด Software")
        act_toggle_type.triggered.connect(lambda: self.action_requested.emit("toggle_type", self.game))
        menu.addSeparator()

        if self.game.get("is_favorite"):
            act_fav = menu.addAction("★ Remove from Favorites")
        else:
            act_fav = menu.addAction("⭐ Add to Favorites (ปักหมุดไว้บนสุด)")
        act_fav.triggered.connect(lambda: self.action_requested.emit("toggle_favorite", self.game))
        menu.addSeparator()

        # Border Color submenu
        color_menu = menu.addMenu("🎨 Border Color (สีกรอบ)")
        curr_color = (self.game.get("border_color") or "").lower()

        categories = self.db.get_border_categories() if self.db else DEFAULT_BORDER_CATEGORIES
        for item in categories:
            hex_code = item.get("color")
            label = item.get("name") or hex_code
            is_active = bool(hex_code and hex_code.lower() == curr_color)
            prefix = "✔ " if is_active else "   "
            act = color_menu.addAction(f"{prefix}■ {label}")
            act.triggered.connect(lambda _, c=hex_code: self.action_requested.emit(f"set_border_color:{c}", self.game))

        color_menu.addSeparator()
        is_none_active = not bool(curr_color)
        prefix_none = "✔ " if is_none_active else "   "
        act_none = color_menu.addAction(f"{prefix_none}⚪ ล้างสีกรอบ (Default / ไม่มีสี)")
        act_none.triggered.connect(lambda: self.action_requested.emit("set_border_color:None", self.game))

        color_menu.addSeparator()
        act_custom_color = color_menu.addAction("⚙ ตั้งชื่อหมวดหมู่ & จัดการสี (Manage Colors)...")
        act_custom_color.triggered.connect(lambda: self.action_requested.emit("choose_border_color", self.game))

        # Platform / Store submenu
        plat_menu = menu.addMenu("🏷️ แพลตฟอร์ม (Platform / Store)")
        curr_plat = get_game_platform(self.game)
        manual_override = self.game.get("platform")

        platform_options = [
            ("auto", "🔄 Auto-detect (ตรวจจับอัตโนมัติ)"),
            ("steam", "Steam"),
            ("epic", "Epic Games"),
            ("ubisoft", "Ubisoft"),
            ("gog", "GOG Galaxy"),
            ("ea", "EA App"),
            ("bluestacks", "Android (BlueStacks)"),
            ("googleplay", "Google Play Games"),
            ("local", "📁 Local / Standalone PC"),
        ]
        for p_id, p_label in platform_options:
            if p_id == "auto":
                is_active = not bool(manual_override)
            else:
                is_active = (manual_override == p_id) if manual_override else (curr_plat == p_id)
            prefix = "✔ " if is_active else "   "
            ico = get_platform_icon(p_id) if p_id in ("steam", "epic", "ubisoft", "gog", "ea", "bluestacks", "googleplay") else QIcon()
            p_act = plat_menu.addAction(ico, f"{prefix}{p_label}")
            p_act.triggered.connect(lambda _, pid=p_id: self.action_requested.emit(f"set_platform:{pid}", self.game))

        menu.addSeparator()
        act_upload_cover = menu.addAction("🖼 Change Cover (Upload Image)")
        act_search_cover = menu.addAction("🔍 Search Cover Online / Link")
        act_refresh_steam = None
        if not is_sw:
            act_refresh_steam = menu.addAction("🔄 Auto-Update from Steam (ใช้ชื่อนี้)")
        act_rename = menu.addAction("✏ Rename Software" if is_sw else "✏ Rename Game")
        act_change_exe = menu.addAction("🎯 Change Target / Executable (.exe, .bat)")
        act_open_dir = None
        if not google_play.is_google_play_game(self.game):  # Play Games titles have no folder of their own
            act_open_dir = menu.addAction("📂 Open Folder" if is_sw else "📂 Open Game Folder")
        menu.addSeparator()
        act_remove = menu.addAction("🗑 Remove from Library")
        act_delete_files = None
        if not is_sw and get_game_platform(self.game) == "local":
            act_delete_files = menu.addAction("⚠ ลบเกมออกจากเครื่อง (ลบทั้งโฟลเดอร์)...")

        action = menu.exec(pos)
        if action == act_play:
            self.play_requested.emit(self.game)
        elif act_play_direct and action == act_play_direct:
            self.action_requested.emit("launch_direct_exe", self.game)
        elif action == act_upload_cover:
            self.action_requested.emit("upload_cover", self.game)
        elif action == act_search_cover:
            self.action_requested.emit("search_cover", self.game)
        elif act_refresh_steam and action == act_refresh_steam:
            self.action_requested.emit("refresh_steam", self.game)
        elif action == act_rename:
            self.action_requested.emit("rename", self.game)
        elif action == act_change_exe:
            self.action_requested.emit("change_exe", self.game)
        elif act_open_dir and action == act_open_dir:
            self.action_requested.emit("open_dir", self.game)
        elif action == act_remove:
            self.action_requested.emit("remove", self.game)
        elif act_delete_files and action == act_delete_files:
            self.action_requested.emit("delete_from_disk", self.game)


class DeleteFolderWorker(QThread):
    """Deletes (or moves to Recycle Bin) a game folder off the UI thread."""
    done = pyqtSignal(bool, str)

    def __init__(self, folder: str, permanent: bool, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.permanent = permanent

    def run(self):
        import game_files
        try:
            ok, err = game_files.delete_folder(self.folder, self.permanent)
        except Exception as e:
            ok, err = False, str(e)
        self.done.emit(ok, err)


class SilentUpdateCheckThread(QThread):
    update_found = pyqtSignal(dict)

    def run(self):
        try:
            info = updater.check_for_updates()
            if info:
                self.update_found.emit(info)
        except Exception as e:
            print(f"[SilentUpdateCheckThread] Error: {e}")


class BackgroundWidget(QWidget):
    """
    Central widget that renders the application background.
    Supports:
    - Base theme: 'dark' (#0e141b) or 'light' (#f1f5f9)
    - Custom background image scaled to cover the window
    - Adjustable opacity for the image over the base theme color
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.theme_mode = "dark"
        self.bg_image_path = ""
        self.bg_opacity = 0.3
        self._pixmap = None
        self._cached_path = None

    def update_settings(self, theme_mode: str, bg_image_path: str, bg_opacity: float):
        self.theme_mode = theme_mode
        self.bg_image_path = bg_image_path
        self.bg_opacity = max(0.0, min(1.0, bg_opacity))

        if bg_image_path != self._cached_path:
            self._cached_path = bg_image_path
            if bg_image_path and os.path.exists(bg_image_path):
                self._pixmap = QPixmap(bg_image_path)
            else:
                self._pixmap = None

        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        # 1. Base color (Dark or Light)
        if self.theme_mode == "light":
            base_color = QColor("#f1f5f9")
        else:
            base_color = QColor("#0e141b")

        painter.fillRect(self.rect(), base_color)

        # 2. Custom background image if present
        if self._pixmap and not self._pixmap.isNull() and self.bg_opacity > 0:
            painter.setOpacity(self.bg_opacity)
            scaled = self._pixmap.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GameVault - Game & Software Library by MeN9CH")
        self.resize(1180, 780)
        self.setMinimumSize(880, 560)

        # Init Database
        base_dir = get_app_dir()
        db_path = str(base_dir / "games.json")
        covers_dir = str(base_dir / "covers")
        self.db = LibraryDB(db_path=db_path, covers_dir=covers_dir)

        icon_path = get_asset_path("icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        # Card size setting
        self.card_size = self.db.get_setting("card_size", 180)
        self.current_filter_category = "all"  # "all", "favorite", "software", "steam", "other"
        self.tab_buttons: Dict[str, QPushButton] = {}

        self.scanner_thread: Optional[ScannerThread] = None
        self.cover_thread: Optional[CoverFetchWorker] = None
        self.update_check_thread: Optional[SilentUpdateCheckThread] = None
        self.card_widgets: Dict[str, GameCard] = {}

        self.setAcceptDrops(True)
        self._force_quit = False

        # Debounce timer for instant search responsiveness (smooth 60+ FPS without typing stutter)
        self.search_timer = QtCore.QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(120)
        self.search_timer.timeout.connect(lambda: self.rearrange_grid(update_tabs=False))

        # Debounce timer for instant, silky-smooth thumbnail size slider (60 FPS without stutter)
        self.size_timer = QtCore.QTimer(self)
        self.size_timer.setSingleShot(True)
        self.size_timer.setInterval(20)
        self.size_timer.timeout.connect(self._apply_card_size_debounced)

        # Debounce timer for window resizing (eliminates layout stutter and multi-timer lag during drag)
        self.resize_debounce_timer = QtCore.QTimer(self)
        self.resize_debounce_timer.setSingleShot(True)
        self.resize_debounce_timer.setInterval(45)
        self.resize_debounce_timer.timeout.connect(lambda: self.rearrange_grid(update_tabs=False))

        self.setup_ui()
        self.apply_theme_settings()
        self.setup_system_tray()
        self.load_games_to_ui()
        self.check_missing_covers()

        # Startup auto-check for new games if enabled
        if self.db.get_setting("auto_scan_on_startup", True):
            QtCore.QTimer.singleShot(1000, lambda: self.start_monitored_scan(silent=True))

        # Startup auto-check for application updates in background
        if self.db.get_setting("auto_check_updates", True):
            QtCore.QTimer.singleShot(3000, self.check_app_updates_silently)

        # Startup and periodic check for Steam game installation status (every 25 seconds)
        self.steam_check_timer = QtCore.QTimer(self)
        self.steam_check_timer.setInterval(25000)
        self.steam_check_timer.timeout.connect(self.check_steam_status_silent)
        self.steam_check_timer.start()
        QtCore.QTimer.singleShot(2000, self.check_steam_status_silent)

        # Check if the application directory was relocated since last exclusion setup
        QtCore.QTimer.singleShot(2500, self.check_defender_relocation_on_startup)

    def check_defender_relocation_on_startup(self):
        """Notifies user if GameVault directory was moved after Windows Defender exclusion was configured."""
        saved = self.db.get_setting("last_defender_excluded_path", None) if self.db else None
        if not saved:
            return
        cur_dir = get_app_dir()
        if os.path.normpath(str(cur_dir)).lower() != os.path.normpath(str(saved)).lower():
            if hasattr(self, 'tray_icon') and self.tray_icon and self.tray_icon.isVisible():
                self.tray_icon.showMessage(
                    "GameVault - ตรวจพบการย้ายโฟลเดอร์",
                    "โฟลเดอร์ของโปรแกรมมีการเปลี่ยนตำแหน่ง กรุณาเปิด Settings เพื่อกดอัปเดตข้อยกเว้นใน Windows Defender ครับ",
                    QSystemTrayIcon.MessageIcon.Warning,
                    6000
                )

    def check_app_updates_silently(self):
        self.update_check_thread = SilentUpdateCheckThread(self)
        self.update_check_thread.update_found.connect(self.on_startup_update_found)
        self.update_check_thread.start()

    def on_startup_update_found(self, update_info: dict):
        new_v = update_info.get("version", "")
        reply = QMessageBox.question(
            self,
            "🚀 พบอัปเดตใหม่ - GameVault",
            f"พบ GameVault เวอร์ชันใหม่ (v{new_v}) ออกแล้ว!\n\nต้องการดูรายละเอียดการอัปเดตและติดตั้งทันทีหรือไม่?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            dlg = updater.UpdateDialog(update_info, parent=self)
            exec_dialog(dlg)

    def setup_ui(self):
        self.setStyleSheet(f"""
            QMainWindow {{ background-color: {BG_MAIN}; }}
            QWidget {{ font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif; }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 0px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(255, 255, 255, 0.20);
                min-height: 28px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {ACCENT_BLUE};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                background: none;
                border: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
        """)

        self.central_bg_widget = BackgroundWidget()
        main_layout = QVBoxLayout(self.central_bg_widget)
        main_layout.setContentsMargins(16, 14, 16, 14)
        main_layout.setSpacing(10)

        # ---------------- Top Navigation Bar ----------------
        header_widget = QWidget()
        header_widget.setFixedHeight(44)
        header = QHBoxLayout(header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        # Brand / Title
        self.brand_title = QLabel("🎮 GameVault")
        self.brand_title.setStyleSheet(f"color: {ACCENT_BLUE}; font-size: 14px; font-weight: bold; margin-right: 4px;")
        header.addWidget(self.brand_title)

        # Unified Add & Scan Button with Dropdown Menu
        self.add_btn = QPushButton("➕ เพิ่ม / สแกนเกม ▾")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setToolTip("เพิ่มเกมเดี่ยว หรือสแกนหาเกมในโฟลเดอร์/ไดรฟ์ (Add Game or Scan Library)")
        self.add_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {ACCENT_BLUE};
                color: #08111e;
                font-weight: bold;
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 12px;
                border: 1px solid {ACCENT_BLUE};
            }}
            QPushButton:hover {{
                background-color: #7dd3fc;
                border-color: #7dd3fc;
            }}
        """)
        self.add_menu = QMenu(self)
        self.add_menu.setStyleSheet(f"""
            QMenu {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 8px;
                padding: 6px;
            }}
            QMenu::item {{
                padding: 8px 20px;
                border-radius: 5px;
                font-size: 12px;
            }}
            QMenu::item:selected {{
                background-color: {BG_CARD_HOVER};
                color: {ACCENT_BLUE};
            }}
            QMenu::separator {{
                height: 1px;
                background-color: {BORDER_DEFAULT};
                margin: 4px 8px;
            }}
        """)

        act_add_g = self.add_menu.addAction("🎮 เพิ่มเกมเดี่ยว (Add Game .exe / .bat / .lnk)...")
        act_add_s = self.add_menu.addAction("💻 เพิ่มโปรแกรมเดี่ยว (Add Software .exe / .bat / .lnk)...")
        self.add_menu.addSeparator()

        act_scan_folder = self.add_menu.addAction("📁 สแกนโฟลเดอร์หาเกม (Scan Custom Folder)...")
        act_scan_folder.triggered.connect(self.scan_custom_folder)

        # Drive scan submenu
        scan_drive_menu = self.add_menu.addMenu("💽 สแกนทั้งไดรฟ์ (Scan Drive)...")
        scan_drive_menu.setStyleSheet(self.add_menu.styleSheet())
        drives = scanner.get_available_drives()
        for d in drives:
            act_d = scan_drive_menu.addAction(f"สแกนไดรฟ์ {d}")
            act_d.triggered.connect(lambda checked=False, drive=d: self.scan_specified_drive(drive))

        act_check_new = self.add_menu.addAction("🔄 ตรวจหาเกมใหม่ (Check New Games in Monitored Folders)")
        act_check_new.triggered.connect(lambda: self.start_monitored_scan(silent=False))

        self.add_menu.addSeparator()
        act_steam_sync = self.add_menu.addAction(get_platform_icon("steam"), "ซิงค์คลัง Steam (Sync Steam Library)...")
        act_steam_sync.triggered.connect(self.start_steam_sync)
        act_gplay = self.add_menu.addAction(get_platform_icon("googleplay"), "นำเข้าเกมจาก Google Play Games...")
        act_gplay.triggered.connect(self.import_google_play_games)

        act_add_g.triggered.connect(lambda: self.add_single_item_manually(is_software=False))
        act_add_s.triggered.connect(lambda: self.add_single_item_manually(is_software=True))
        self.add_btn.setMenu(self.add_menu)
        header.addWidget(self.add_btn)

        # Compatibility attributes
        self.drive_combo = None
        self.scan_drive_btn = None
        self.scan_folder_btn = None
        self.sync_btn = None
        self.steam_sync_btn = None

        # Settings & API Key Button
        self.settings_btn = QPushButton("⚙ Settings")
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.setToolTip("ตั้งค่าโปรแกรม, โฟลเดอร์คลังเกม และ SteamGridDB API Key")
        self.settings_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton:hover {{ background-color: {BG_CARD}; border-color: {BORDER_HOVER}; color: {ACCENT_BLUE}; }}
        """)
        self.settings_btn.clicked.connect(self.open_settings)
        header.addWidget(self.settings_btn)

        # Supporters / Donate Button
        self.donate_btn = QPushButton("💚 สนับสนุน")
        self.donate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.donate_btn.setToolTip("สแกน QR บริจาค / ดูรายชื่อผู้สนับสนุน / ส่งหลักฐาน")
        self.donate_btn.setStyleSheet("""
            QPushButton {
                background-color: #064e3b;
                color: #34d399;
                border: 1px solid #059669;
                border-radius: 6px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #059669;
                color: white;
            }
        """)
        self.donate_btn.clicked.connect(self.open_supporters_dialog)
        header.addWidget(self.donate_btn)

        header.addStretch()

        # Thumbnail Size Zoom Slider
        self.zoom_lbl = QLabel("Size:")
        self.zoom_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600;")
        header.addWidget(self.zoom_lbl)

        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(120, 260)
        self.size_slider.setValue(self.card_size)
        self.size_slider.setFixedWidth(65)
        self.size_slider.setStyleSheet(f"""
            QSlider::groove:horizontal {{
                height: 6px;
                background: {BG_PANEL};
                border-radius: 3px;
            }}
            QSlider::sub-page:horizontal {{
                background: {ACCENT_BLUE};
                border-radius: 3px;
            }}
            QSlider::handle:horizontal {{
                background: {TEXT_PRIMARY};
                border: 2px solid {ACCENT_BLUE};
                width: 14px;
                margin-top: -4px;
                margin-bottom: -4px;
                border-radius: 7px;
            }}
        """)
        self.size_slider.valueChanged.connect(self.on_card_size_changed)
        self.size_slider.sliderReleased.connect(self.on_card_size_slider_released)
        header.addWidget(self.size_slider)

        # Search Bar
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍 ค้นหาในคลัง (Search)...")
        self.search_input.setFixedWidth(190)
        self.search_input.setStyleSheet(f"""
            QLineEdit {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                padding: 6px 10px;
                font-size: 12px;
            }}
            QLineEdit:focus {{ border-color: {ACCENT_BLUE}; }}
        """)
        self.search_input.textChanged.connect(self.filter_games)
        header.addWidget(self.search_input)

        # Count Badge & Refresh Button
        count_box = QHBoxLayout()
        count_box.setSpacing(6)
        count_box.setContentsMargins(0, 0, 0, 0)

        self.count_badge = QLabel("0 Items")
        self.count_badge.setStyleSheet(f"""
            background-color: {BG_PANEL};
            color: {TEXT_MUTED};
            border-radius: 6px;
            padding: 5px 10px;
            font-size: 11px;
            font-weight: 600;
        """)
        count_box.addWidget(self.count_badge)

        self.refresh_lib_btn = QPushButton("🔄")
        self.refresh_lib_btn.setFixedSize(26, 26)
        self.refresh_lib_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_lib_btn.setToolTip("รีเฟรชคลังเกม และตรวจหาเกมใหม่ในโฟลเดอร์ที่บันทึกไว้ (Refresh & Scan)")
        self.refresh_lib_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {BG_PANEL};
                color: {TEXT_MUTED};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 6px;
                font-size: 11px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: {BG_CARD};
                border-color: {ACCENT_BLUE};
                color: {ACCENT_BLUE};
            }}
            QPushButton:pressed {{
                background-color: #1e293b;
            }}
            QPushButton:disabled {{
                color: #475569;
                border-color: #1e293b;
                background-color: {BG_PANEL};
            }}
        """)
        self.refresh_lib_btn.clicked.connect(self.on_refresh_clicked)
        count_box.addWidget(self.refresh_lib_btn)

        header.addLayout(count_box)

        main_layout.addWidget(header_widget)

        # ---------------- Filter & Library Category Tabs ----------------
        tab_widget = QWidget()
        tab_widget.setFixedHeight(36)
        tab_row = QHBoxLayout(tab_widget)
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(8)

        tab_icon = QLabel("📁 Library:")
        self.tab_icon = tab_icon
        self.tab_icon.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 13px; font-weight: bold;")
        tab_row.addWidget(tab_icon)

        self.tab_all_btn = QPushButton("🎮 All Games")
        self.tab_fav_btn = QPushButton("⭐ Favorites")
        self.tab_software_btn = QPushButton("💻 Software")
        self.tab_steam_btn = QPushButton("Steam")
        self.tab_steam_btn.setIcon(get_platform_icon("steam"))
        self.tab_steam_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_epic_btn = QPushButton("Epic")
        self.tab_epic_btn.setIcon(get_platform_icon("epic"))
        self.tab_epic_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_ubisoft_btn = QPushButton("Ubisoft")
        self.tab_ubisoft_btn.setIcon(get_platform_icon("ubisoft"))
        self.tab_ubisoft_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_gog_btn = QPushButton("GOG")
        self.tab_gog_btn.setIcon(get_platform_icon("gog"))
        self.tab_gog_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_ea_btn = QPushButton("EA")
        self.tab_ea_btn.setIcon(get_platform_icon("ea"))
        self.tab_ea_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_bluestacks_btn = QPushButton("Android")
        self.tab_bluestacks_btn.setIcon(get_platform_icon("android"))
        self.tab_bluestacks_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_googleplay_btn = QPushButton("Google Play Games")
        self.tab_googleplay_btn.setIcon(get_platform_icon("googleplay"))
        self.tab_googleplay_btn.setIconSize(QtCore.QSize(16, 16))

        self.tab_other_btn = QPushButton("📁 Local / Non-Steam")

        self.tab_buttons = {
            "all": self.tab_all_btn,
            "favorite": self.tab_fav_btn,
            "software": self.tab_software_btn,
            "steam": self.tab_steam_btn,
            "epic": self.tab_epic_btn,
            "ubisoft": self.tab_ubisoft_btn,
            "gog": self.tab_gog_btn,
            "ea": self.tab_ea_btn,
            "bluestacks": self.tab_bluestacks_btn,
            "googleplay": self.tab_googleplay_btn,
            "other": self.tab_other_btn
        }

        for cat, btn in self.tab_buttons.items():
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, c=cat: self.set_filter_category(c))
            tab_row.addWidget(btn)

        tab_row.addStretch()
        main_layout.addWidget(tab_widget)

        # Scanning Progress Banner
        self.progress_frame = QFrame()
        self.progress_frame.setVisible(False)
        self.progress_frame.setStyleSheet(f"""
            QFrame {{
                background-color: {BG_PANEL};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 8px;
                padding: 8px;
            }}
        """)
        p_lay = QHBoxLayout(self.progress_frame)
        p_lay.setContentsMargins(8, 4, 8, 4)

        self.progress_label = QLabel("Scanning games...")
        self.progress_label.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 12px;")
        p_lay.addWidget(self.progress_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(12)
        self.progress_bar.setStyleSheet(f"""
            QProgressBar {{
                background-color: {BG_MAIN};
                border-radius: 6px;
                text-align: center;
            }}
            QProgressBar::chunk {{
                background-color: {ACCENT_BLUE};
                border-radius: 6px;
            }}
        """)
        p_lay.addWidget(self.progress_bar)

        self.cancel_scan_btn = QPushButton("Cancel")
        self.cancel_scan_btn.setStyleSheet(f"""
            QPushButton {{
                background-color: #ef4444;
                color: white;
                border-radius: 4px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{ background-color: #dc2626; }}
        """)
        self.cancel_scan_btn.clicked.connect(self.cancel_scan)
        p_lay.addWidget(self.cancel_scan_btn)
        main_layout.addWidget(self.progress_frame)

        # Main Library Scroll Area with Grid
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setAutoFillBackground(False)
        self.scroll_area.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollArea > QWidget > QWidget { background: transparent; }
        """)
        self.scroll_area.viewport().setAutoFillBackground(False)
        self.scroll_area.viewport().setStyleSheet("background: transparent;")

        self.grid_container = QWidget()
        self.grid_container.setAutoFillBackground(False)
        self.grid_container.setStyleSheet("background: transparent;")
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setSpacing(14)
        self.grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.grid_layout.setContentsMargins(2, 2, 2, 16)
        self.scroll_area.setWidget(self.grid_container)

        main_layout.addWidget(self.scroll_area, stretch=1)

        # Empty State Centered Widget
        self.empty_widget = QWidget()
        self.empty_widget.setStyleSheet("background: transparent;")
        empty_box = QVBoxLayout(self.empty_widget)
        empty_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_box.setSpacing(12)

        self.empty_icon = QLabel("🎮")
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_icon.setStyleSheet("font-size: 64px;")
        empty_box.addWidget(self.empty_icon)

        self.empty_title = QLabel("No games in your library yet")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title.setStyleSheet(f"color: {TEXT_PRIMARY}; font-size: 20px; font-weight: bold;")
        empty_box.addWidget(self.empty_title)

        self.empty_desc = QLabel(
            "Select a drive or folder above and click 'Scan Drive' to detect games,\nor click '+ Add Game' to add manually."
        )
        self.empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_desc.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 14px; line-height: 1.5;")
        empty_box.addWidget(self.empty_desc)

        self.empty_widget.setVisible(False)
        main_layout.addWidget(self.empty_widget, stretch=1)

        self.setCentralWidget(self.central_bg_widget)

    def get_theme_colors(self) -> dict:
        theme_mode = self.db.get_setting("theme_mode", "dark") if self.db else "dark"
        if theme_mode == "light":
            return {
                "theme_mode": "light",
                "bg_main": "#f1f5f9",
                "bg_panel": "#ffffff",
                "bg_card": "#ffffff",
                "bg_card_hover": "#f8fafc",
                "text_primary": "#0f172a",
                "text_muted": "#64748b",
                "border_default": "#cbd5e1",
                "border_hover": "#94a3b8",
            }
        else:
            return {
                "theme_mode": "dark",
                "bg_main": "#0e141b",
                "bg_panel": "#151f28",
                "bg_card": "#151f28",
                "bg_card_hover": "#1e293b",
                "text_primary": "#f8fafc",
                "text_muted": "#94a3b8",
                "border_default": "#334155",
                "border_hover": "#475569",
            }

    def apply_theme_settings(self):
        theme_mode = self.db.get_setting("theme_mode", "dark") if self.db else "dark"
        bg_image = self.db.get_setting("bg_image_path", "") if self.db else ""
        bg_opacity = (self.db.get_setting("bg_opacity", 30) if self.db else 30) / 100.0

        if hasattr(self, 'central_bg_widget'):
            self.central_bg_widget.update_settings(theme_mode, bg_image, bg_opacity)

        colors = self.get_theme_colors()

        sb_handle_color = "rgba(15, 23, 42, 0.25)" if theme_mode == "light" else "rgba(255, 255, 255, 0.20)"

        # Update QMainWindow scrollbars and main background
        self.setStyleSheet(f"""
            QMainWindow {{ background-color: {colors['bg_main']}; }}
            QWidget {{ font-family: 'Noto Sans Thai', 'Segoe UI Variable', 'Segoe UI', 'Leelawadee UI', sans-serif; }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 0px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical {{
                background: {sb_handle_color};
                min-height: 28px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {ACCENT_BLUE};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                background: none;
                border: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
        """)

        if hasattr(self, 'drive_lbl') and self.drive_lbl:
            self.drive_lbl.setStyleSheet(f"color: {colors['text_muted']}; font-size: 12px; font-weight: 600;")
        if hasattr(self, 'zoom_lbl') and self.zoom_lbl:
            self.zoom_lbl.setStyleSheet(f"color: {colors['text_muted']}; font-size: 12px; font-weight: 600;")
        if hasattr(self, 'tab_icon') and self.tab_icon:
            self.tab_icon.setStyleSheet(f"color: {colors['text_muted']}; font-size: 13px; font-weight: bold;")

        if hasattr(self, 'drive_combo') and self.drive_combo:
            self.drive_combo.setStyleSheet(f"""
                QComboBox {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_primary']};
                    border: 1px solid {colors['border_default']};
                    border-radius: 6px;
                    padding: 5px 8px;
                    font-weight: bold;
                    min-width: 60px;
                    font-size: 12px;
                }}
                QComboBox::drop-down {{ border: none; }}
                QComboBox QAbstractItemView {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_primary']};
                    selection-background-color: {colors['bg_card_hover']};
                }}
            """)

        if hasattr(self, 'scan_folder_btn') and self.scan_folder_btn:
            self.scan_folder_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_primary']};
                    border: 1px solid {colors['border_default']};
                    border-radius: 6px;
                    padding: 6px 10px;
                    font-size: 12px;
                    font-weight: 600;
                }}
                QPushButton:hover {{ background-color: {colors['bg_card_hover']}; border-color: {colors['border_hover']}; }}
            """)

        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {ACCENT_BLUE};
                    color: #08111e;
                    border: 1px solid {ACCENT_BLUE};
                    border-radius: 6px;
                    padding: 6px 14px;
                    font-size: 12px;
                    font-weight: bold;
                }}
                QPushButton:hover {{
                    background-color: #7dd3fc;
                    border-color: #7dd3fc;
                }}
            """)

        if hasattr(self, 'add_menu') and self.add_menu:
            self.add_menu.setStyleSheet(f"""
                QMenu {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_primary']};
                    border: 1px solid {colors['border_default']};
                    border-radius: 8px;
                    padding: 6px;
                }}
                QMenu::item {{
                    padding: 8px 20px;
                    border-radius: 5px;
                    font-size: 12px;
                }}
                QMenu::item:selected {{
                    background-color: {colors['bg_card_hover']};
                    color: {ACCENT_BLUE};
                }}
                QMenu::separator {{
                    height: 1px;
                    background-color: {colors['border_default']};
                    margin: 4px 8px;
                }}
            """)

        if hasattr(self, 'settings_btn'):
            self.settings_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_primary']};
                    border: 1px solid {colors['border_default']};
                    border-radius: 6px;
                    padding: 6px 10px;
                    font-size: 12px;
                    font-weight: 600;
                }}
                QPushButton:hover {{ background-color: {colors['bg_card_hover']}; border-color: {colors['border_hover']}; color: {ACCENT_BLUE}; }}
            """)

        if hasattr(self, 'search_input'):
            self.search_input.setStyleSheet(f"""
                QLineEdit {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_primary']};
                    border: 1px solid {colors['border_default']};
                    border-radius: 6px;
                    padding: 6px 10px;
                    font-size: 12px;
                }}
                QLineEdit:focus {{ border-color: {ACCENT_BLUE}; }}
            """)

        if hasattr(self, 'count_badge'):
            self.count_badge.setStyleSheet(f"""
                background-color: {colors['bg_panel']};
                color: {colors['text_muted']};
                border-radius: 6px;
                padding: 5px 10px;
                font-size: 11px;
                font-weight: 600;
            """)

        if hasattr(self, 'refresh_lib_btn'):
            self.refresh_lib_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {colors['bg_panel']};
                    color: {colors['text_muted']};
                    border: 1px solid {colors['border_default']};
                    border-radius: 6px;
                    font-size: 11px;
                    padding: 0px;
                }}
                QPushButton:hover {{
                    background-color: {colors['bg_card_hover']};
                    border-color: {ACCENT_BLUE};
                    color: {ACCENT_BLUE};
                }}
                QPushButton:disabled {{
                    color: #475569;
                    border-color: {colors['border_default']};
                    background-color: {colors['bg_panel']};
                }}
            """)

        if hasattr(self, 'empty_title') and hasattr(self, 'empty_desc'):
            self.empty_title.setStyleSheet(f"color: {colors['text_primary']}; font-size: 20px; font-weight: bold;")
            self.empty_desc.setStyleSheet(f"color: {colors['text_muted']}; font-size: 14px; line-height: 1.5;")

        self.update_tab_styles()
        for card in self.card_widgets.values():
            card.apply_theme_colors(colors)

    def open_settings(self):
        try:
            dlg = SettingsDialog(self.db, parent=self)
            if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
                self.apply_theme_settings()
                for card in self.card_widgets.values():
                    card.update_badges()
                    card.refresh_cover()
                self.rearrange_grid()
                self.rearrange_grid()
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "Settings Error", f"เกิดข้อผิดพลาดในการเปิดหน้าต่างการตั้งค่า:\n{e}")

    def on_card_size_changed(self, val: int):
        # Quantize to steps of 6 to guarantee high cover cache hits and eliminate micro-jitter
        quantized = round(val / 6) * 6
        if quantized == getattr(self, "_last_quantized_size", None):
            return
        self._last_quantized_size = quantized
        self.card_size = quantized
        self.size_timer.start()

    def _apply_card_size_debounced(self):
        # Only visible cards are resized in rearrange_grid, eliminating redundant 300+ card loops
        self.rearrange_grid(update_tabs=False)

    def on_card_size_slider_released(self):
        # Save setting to disk only when user releases the slider handle
        if self.db:
            self.db.set_setting("card_size", self.card_size)

    def set_filter_category(self, cat: str):
        self.current_filter_category = cat
        self.update_tab_styles()
        self.rearrange_grid()

    def update_tab_styles(self):
        games = self.db.get_all_games()
        hide_demos = self.db.get_setting("hide_steam_demos", True) if self.db else True
        game_items = [
            g for g in games
            if not (g.get("is_software") or g.get("item_type") == "software")
            and not (hide_demos and is_game_demo_or_playtest(g))
        ]
        software_items = [g for g in games if (g.get("is_software") or g.get("item_type") == "software")]
        total_game_count = sum(1 for g in game_items if bool(g.get("is_installed", True)))
        software_count = len(software_items)
        fav_count = sum(
            1 for g in games
            if g.get("is_favorite")
            and not (hide_demos and not (g.get("is_software") or g.get("item_type") == "software") and is_game_demo_or_playtest(g))
        )

        counts = {
            "steam": 0,
            "epic": 0,
            "ubisoft": 0,
            "gog": 0,
            "ea": 0,
            "bluestacks": 0,
            "googleplay": 0,
            "other": 0
        }
        for g in game_items:
            p = get_game_platform(g)
            if p == "local":
                counts["other"] += 1
            elif p in counts:
                counts[p] += 1
            else:
                counts["other"] += 1

        self.tab_all_btn.setText(f"🎮 All Games ({total_game_count})")
        self.tab_fav_btn.setText(f"⭐ Favorites ({fav_count})")
        self.tab_software_btn.setText(f"💻 Software ({software_count})")

        self.tab_steam_btn.setIcon(get_platform_icon("steam"))
        self.tab_steam_btn.setIconSize(QtCore.QSize(16, 16))
        self.tab_steam_btn.setText(f"Steam ({counts['steam']})")

        self.tab_epic_btn.setIcon(get_platform_icon("epic"))
        self.tab_epic_btn.setIconSize(QtCore.QSize(16, 16))
        self.tab_epic_btn.setText(f"Epic ({counts['epic']})")

        self.tab_ubisoft_btn.setIcon(get_platform_icon("ubisoft"))
        self.tab_ubisoft_btn.setIconSize(QtCore.QSize(16, 16))
        self.tab_ubisoft_btn.setText(f"Ubisoft ({counts['ubisoft']})")

        self.tab_gog_btn.setIcon(get_platform_icon("gog"))
        self.tab_gog_btn.setIconSize(QtCore.QSize(16, 16))
        self.tab_gog_btn.setText(f"GOG ({counts['gog']})")

        self.tab_ea_btn.setIcon(get_platform_icon("ea"))
        self.tab_ea_btn.setIconSize(QtCore.QSize(16, 16))
        self.tab_ea_btn.setText(f"EA ({counts['ea']})")

        self.tab_bluestacks_btn.setIcon(get_platform_icon("android"))
        self.tab_bluestacks_btn.setIconSize(QtCore.QSize(16, 16))
        self.tab_bluestacks_btn.setText(f"Android ({counts['bluestacks']})")
        self.tab_googleplay_btn.setText(f"Google Play Games ({counts['googleplay']})")

        self.tab_other_btn.setText(f"📁 Local / Other ({counts['other']})")

        # Dynamically show launcher tabs if count > 0, or if currently active
        optional_tabs = ["epic", "ubisoft", "gog", "ea", "bluestacks", "googleplay"]
        for opt in optional_tabs:
            btn = self.tab_buttons[opt]
            btn.setVisible(counts[opt] > 0 or self.current_filter_category == opt)

        # Active / Inactive styles
        for cat, btn in self.tab_buttons.items():
            if cat == self.current_filter_category:
                if cat == "steam":
                    btn.setStyleSheet("background-color: #0c2738; color: #38bdf8; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #1e608f;")
                elif cat == "favorite":
                    btn.setStyleSheet("background-color: #ca8a04; color: white; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #facc15;")
                elif cat == "software":
                    btn.setStyleSheet("background-color: #312e81; color: #a5b4fc; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #4f46e5;")
                elif cat == "epic":
                    btn.setStyleSheet("background-color: #18181b; color: #facc15; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #ca8a04;")
                elif cat == "ubisoft":
                    btn.setStyleSheet("background-color: #0f172a; color: #60a5fa; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #2563eb;")
                elif cat == "gog":
                    btn.setStyleSheet("background-color: #2e1065; color: #c084fc; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #7c3aed;")
                elif cat == "ea":
                    btn.setStyleSheet("background-color: #2a0808; color: #f87171; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #dc2626;")
                elif cat == "bluestacks":
                    btn.setStyleSheet("background-color: #064e3b; color: #34d399; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #059669;")
                elif cat == "googleplay":
                    btn.setStyleSheet("background-color: #052e2b; color: #5eead4; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid #0d9488;")
                else:
                    btn.setStyleSheet(f"background-color: {ACCENT_BLUE}; color: #08111e; font-weight: bold; border-radius: 6px; padding: 6px 14px; border: 1px solid {ACCENT_BLUE};")
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: {BG_PANEL};
                        color: {TEXT_MUTED};
                        border: 1px solid {BORDER_DEFAULT};
                        border-radius: 6px;
                        padding: 6px 14px;
                        font-weight: 600;
                    }}
                    QPushButton:hover {{
                        background-color: {BG_CARD};
                        color: {TEXT_PRIMARY};
                        border-color: {BORDER_HOVER};
                    }}
                """)

    def get_filtered_games(self) -> List[Dict]:
        games = self.db.get_all_games()
        hide_demos = self.db.get_setting("hide_steam_demos", True) if self.db else True

        # Sort: 1. Installed games first, 2. Favorites, 3. Alphabetical by title
        games.sort(key=lambda x: (
            not bool(x.get("is_installed", True)),
            not bool(x.get("is_favorite", False)),
            x["name"].lower()
        ))

        filtered = []
        for g in games:
            is_sw = bool(g.get("is_software") or g.get("item_type") == "software")
            p = get_game_platform(g)

            # Filter out Demos & Playtests if enabled
            if hide_demos and not is_sw and is_game_demo_or_playtest(g):
                continue

            if self.current_filter_category == "software":
                if not is_sw:
                    continue
            else:
                if is_sw and self.current_filter_category != "favorite":
                    continue
                if self.current_filter_category == "favorite" and not g.get("is_favorite"):
                    continue
                elif self.current_filter_category == "steam" and p != "steam":
                    continue
                elif self.current_filter_category == "epic" and p != "epic":
                    continue
                elif self.current_filter_category == "ubisoft" and p != "ubisoft":
                    continue
                elif self.current_filter_category == "gog" and p != "gog":
                    continue
                elif self.current_filter_category == "ea" and p != "ea":
                    continue
                elif self.current_filter_category == "bluestacks" and p != "bluestacks":
                    continue
                elif self.current_filter_category == "googleplay" and p != "googleplay":
                    continue
                elif self.current_filter_category == "other" and p != "local":
                    continue
                elif self.current_filter_category == "all" and not bool(g.get("is_installed", True)):
                    continue
            filtered.append(g)
        return filtered

    def scan_specified_drive(self, drive: str):
        if not drive:
            return
        self.db.add_monitored_folder(drive)
        self.start_scan(drive)

    def scan_selected_drive(self, drive: str = None):
        target = drive or (self.drive_combo.currentText() if hasattr(self, 'drive_combo') and self.drive_combo else None)
        if not target:
            return
        self.scan_specified_drive(target)

    def scan_custom_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder to Scan for Games")
        if folder:
            self.db.add_monitored_folder(folder)
            self.start_scan(folder)

    def check_steam_status_silent(self):
        """Silently checks if any uninstalled Steam game was recently installed in Steam, or vice versa."""
        try:
            import steam_sync
            changed = steam_sync.check_and_update_installed_steam_games(self.db)
            if changed > 0:
                self.load_games_to_ui()
        except Exception as e:
            print(f"[check_steam_status_silent] Error: {e}")

        # Same timer: pick up games newly installed through Google Play Games
        try:
            if self.db.get_setting("auto_scan_on_startup", True) and google_play.auto_add_new_games(self.db):
                self.load_games_to_ui()
                self.check_missing_covers()
        except Exception as e:
            print(f"[auto_add_google_play] Error: {e}")

    def on_refresh_clicked(self):
        """Refreshes library UI and scans monitored directories for newly added games."""
        if self.scanner_thread and self.scanner_thread.isRunning():
            return

        # 0. Check Steam installation status first
        self.check_steam_status_silent()

        # 1. Reload existing games into UI grid & tabs
        self.load_games_to_ui()

        # 2. Check monitored folders for any new games installed
        monitored = self.db.get_monitored_folders()
        if monitored:
            self.start_monitored_scan(silent=False)
        else:
            QMessageBox.information(
                self,
                "🔄 รีเฟรชคลังเกม (Refresh Library)",
                "รีเฟรชคลังเกมเรียบร้อยแล้ว!\n\n"
                "💡 หมายเหตุ: ยังไม่มีโฟลเดอร์ตรวจหาเกมในระบบ\n"
                "หากต้องการให้โปรแกรมตรวจหาและเพิ่มเกมใหม่ที่ลงเพิ่มอัตโนมัติ "
                "สามารถไปที่ปุ่ม ⚙ Settings ➔ หน้า 'โฟลเดอร์คลังเกม' เพื่อระบุโฟลเดอร์หรือไดร์ฟที่เก็บเกมไว้ได้ครับ"
            )

    def start_scan(self, directory: str):
        if self.scanner_thread and self.scanner_thread.isRunning():
            return

        self.progress_frame.setVisible(True)
        self.progress_label.setText(f"Scanning {directory}...")
        self.progress_bar.setValue(0)
        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setEnabled(False)
        if hasattr(self, 'scan_drive_btn') and self.scan_drive_btn:
            self.scan_drive_btn.setEnabled(False)
        if hasattr(self, 'scan_folder_btn') and self.scan_folder_btn:
            self.scan_folder_btn.setEnabled(False)
        if hasattr(self, 'sync_btn') and self.sync_btn:
            self.sync_btn.setEnabled(False)
        if hasattr(self, 'refresh_lib_btn') and self.refresh_lib_btn:
            self.refresh_lib_btn.setEnabled(False)

        self.scanner_thread = ScannerThread(
            target_dir=directory,
            existing_checker=self.db.is_game_known
        )
        self.scanner_thread.progress.connect(self.on_scan_progress)
        self.scanner_thread.finished_scan.connect(self.on_scan_finished)
        self.scanner_thread.start()

    def start_monitored_scan(self, silent: bool = False):
        if self.scanner_thread and self.scanner_thread.isRunning():
            return

        monitored = self.db.get_monitored_folders()
        if not monitored:
            if not silent:
                QMessageBox.information(
                    self, "No Monitored Folders",
                    "ยังไม่มีโฟลเดอร์เกมในระบบบันทึก\nกรุณาสแกนไดร์ฟ หรือเพิ่มโฟลเดอร์ใน Settings ก่อนครับ"
                )
            return

        self.progress_frame.setVisible(True)
        self.progress_label.setText("Checking for new games in monitored libraries...")
        self.progress_bar.setValue(0)
        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setEnabled(False)
        if hasattr(self, 'scan_drive_btn') and self.scan_drive_btn:
            self.scan_drive_btn.setEnabled(False)
        if hasattr(self, 'scan_folder_btn') and self.scan_folder_btn:
            self.scan_folder_btn.setEnabled(False)
        if hasattr(self, 'sync_btn') and self.sync_btn:
            self.sync_btn.setEnabled(False)
        if hasattr(self, 'refresh_lib_btn') and self.refresh_lib_btn:
            self.refresh_lib_btn.setEnabled(False)

        self.scanner_thread = ScannerThread(
            monitored_dirs=monitored,
            existing_checker=self.db.is_game_known
        )
        self.scanner_thread.progress.connect(self.on_scan_progress)
        self.scanner_thread.finished_scan.connect(lambda res: self.on_monitored_scan_finished(res, silent=silent))
        self.scanner_thread.start()

    def on_monitored_scan_finished(self, results: List[Dict], silent: bool = False):
        self.progress_frame.setVisible(False)
        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setEnabled(True)
        if hasattr(self, 'scan_drive_btn') and self.scan_drive_btn:
            self.scan_drive_btn.setEnabled(True)
        if hasattr(self, 'scan_folder_btn') and self.scan_folder_btn:
            self.scan_folder_btn.setEnabled(True)
        if hasattr(self, 'sync_btn') and self.sync_btn:
            self.sync_btn.setEnabled(True)
        if hasattr(self, 'refresh_lib_btn') and self.refresh_lib_btn:
            self.refresh_lib_btn.setEnabled(True)

        new_count = 0
        newly_added = []
        for item in results:
            if not self.db.is_game_known(exe_path=item["exe_path"], folder_path=item["folder_path"]):
                game = self.db.add_game(
                    name=item["name"],
                    exe_path=item["exe_path"],
                    folder_path=item["folder_path"]
                )
                newly_added.append(game)
                new_count += 1

        if new_count > 0:
            self.load_games_to_ui()
            if newly_added:
                if self.cover_thread and self.cover_thread.isRunning():
                    self.cover_thread.cancel()
                self.cover_thread = CoverFetchWorker(newly_added)
                self.cover_thread.cover_downloaded.connect(self.on_cover_downloaded)
                self.cover_thread.start()

            if not silent:
                QMessageBox.information(
                    self, "🔄 ตรวจหาเกมใหม่ (Scan Complete)",
                    f"ตรวจพบและเพิ่มเกมใหม่ {new_count} เกมเรียบร้อยแล้ว!"
                )
        else:
            if not silent:
                QMessageBox.information(
                    self, "🔄 เป็นปัจจุบันแล้ว (Up to Date)",
                    "ไม่พบเกมใหม่ ทุกเกมในโฟลเดอร์ที่บันทึกไว้เป็นปัจจุบันแล้ว!"
                )

    def start_steam_sync(self):
        if hasattr(self, 'steam_sync_worker') and self.steam_sync_worker and self.steam_sync_worker.isRunning():
            return

        self.progress_frame.setVisible(True)
        self.progress_label.setText("กำลังเชื่อมต่อและซิงค์คลัง Steam...")
        self.progress_bar.setValue(0)
        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setEnabled(False)
        if hasattr(self, 'steam_sync_btn') and self.steam_sync_btn:
            self.steam_sync_btn.setEnabled(False)
            self.steam_sync_btn.setText("⏳ ซิงค์...")

        self.steam_sync_worker = SteamSyncWorker(self.db, parent=self)
        self.steam_sync_worker.progress.connect(self.on_steam_sync_progress)
        self.steam_sync_worker.finished_sync.connect(self.on_steam_sync_finished)
        self.steam_sync_worker.start()

    def on_steam_sync_progress(self, name: str, current: int, total: int):
        pct = int((current / max(1, total)) * 100)
        self.progress_bar.setValue(pct)
        self.progress_label.setText(f"กำลังซิงค์คลัง Steam ({current}/{total}): {name}")

    def update_steam_btn_visibility(self):
        if not hasattr(self, 'steam_sync_btn') or not self.steam_sync_btn:
            return
        show_btn = self.db.get_setting("show_steam_sync_btn", None) if self.db else None
        if show_btn is None:
            # Default: hide if already synced at least once, otherwise show
            has_synced = self.db.get_setting("steam_synced", False) if self.db else False
            self.steam_sync_btn.setVisible(not has_synced)
        else:
            self.steam_sync_btn.setVisible(bool(show_btn))

    def on_steam_sync_finished(self, res: dict):
        self.progress_frame.setVisible(False)
        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setEnabled(True)
        if hasattr(self, 'steam_sync_btn') and self.steam_sync_btn:
            self.steam_sync_btn.setEnabled(True)
            self.steam_sync_btn.setText("Sync Steam")
            self.steam_sync_btn.setIcon(get_platform_icon("steam"))
            self.steam_sync_btn.setIconSize(QtCore.QSize(16, 16))

        if res.get("status") == "error":
            QMessageBox.warning(
                self, "Steam Sync Error",
                f"ไม่สามารถซิงค์คลัง Steam ได้:\n{res.get('message', 'Unknown error')}"
            )
            return

        # Mark as synced so button hides from top toolbar if default
        if self.db:
            self.db.set_setting("steam_synced", True)
        self.update_steam_btn_visibility()

        # Reload games to UI and rearrange
        self.load_games_to_ui()
        self.rearrange_grid()

        installed_count = res.get("installed_total", 0)
        uninstalled_count = res.get("uninstalled_total", 0)
        new_items = res.get("new_installed", 0) + res.get("new_uninstalled", 0)

        msg = (
            f"ซิงค์คลัง Steam สำเร็จเรียบร้อยแล้วครับ!\n\n"
            f"💾 เกมที่ติดตั้งในเครื่อง: {installed_count} เกม (พร้อมเปิดเล่นทันที)\n"
            f"☁️ เกมในคลังรอโหลด: {uninstalled_count} เกม (แสดงเป็นปกสีเทา)\n\n"
            f"💡 เพิ่มเกมใหม่เข้าสู่ GameVault: {new_items} รายการ"
        )
        QMessageBox.information(self, "ซิงค์คลัง Steam สำเร็จ", msg)

    def on_scan_progress(self, folder_name: str, current: int, total: int):
        self.progress_label.setText(f"Scanning ({current}/{total}): {folder_name}")
        if total > 0:
            self.progress_bar.setValue(int((current / total) * 100))

    def cancel_scan(self):
        if self.scanner_thread and self.scanner_thread.isRunning():
            self.scanner_thread.cancel()
            self.progress_label.setText("Cancelling scan...")

    def on_scan_finished(self, results: List[Dict]):
        self.progress_frame.setVisible(False)
        if hasattr(self, 'add_btn') and self.add_btn:
            self.add_btn.setEnabled(True)
        if hasattr(self, 'scan_drive_btn') and self.scan_drive_btn:
            self.scan_drive_btn.setEnabled(True)
        if hasattr(self, 'scan_folder_btn') and self.scan_folder_btn:
            self.scan_folder_btn.setEnabled(True)
        if hasattr(self, 'sync_btn') and self.sync_btn:
            self.sync_btn.setEnabled(True)
        if hasattr(self, 'refresh_lib_btn') and self.refresh_lib_btn:
            self.refresh_lib_btn.setEnabled(True)

        new_count = 0
        newly_added = []
        for item in results:
            if not self.db.is_game_known(exe_path=item["exe_path"], folder_path=item["folder_path"]):
                game = self.db.add_game(
                    name=item["name"],
                    exe_path=item["exe_path"],
                    folder_path=item["folder_path"]
                )
                newly_added.append(game)
                new_count += 1

        self.load_games_to_ui()
        if newly_added:
            if self.cover_thread and self.cover_thread.isRunning():
                self.cover_thread.cancel()
            self.cover_thread = CoverFetchWorker(newly_added)
            self.cover_thread.cover_downloaded.connect(self.on_cover_downloaded)
            self.cover_thread.start()

        if new_count == 0:
            QMessageBox.information(
                self,
                "คลังเกมครบสมบูรณ์",
                f"โฟลเดอร์นี้มีอยู่ในคลังครบหมดแล้ว!\n(ตรวจพบ {len(results)} รายการ ทั้งหมดอยู่ในคลังเรียบร้อยแล้ว ไม่พบเกมใหม่เพิ่มเติม)"
            )
        else:
            QMessageBox.information(
                self,
                "Scan Complete",
                f"สแกนเสร็จสิ้น!\nตรวจพบและเพิ่มเกมใหม่ {new_count} เกมเข้าสู่คลังเรียบร้อยแล้ว (ตรวจพบทั้งหมด {len(results)} เกม)"
            )

    def add_single_item_manually(self, is_software: bool = False):
        title = "Select Software Executable / Script" if is_software else "Select Game Executable / Script"
        file_path, _ = QFileDialog.getOpenFileName(
            self, title, "", "All Supported Files (*.exe *.bat *.cmd *.lnk *.url);;Executables (*.exe);;Batch Files (*.bat *.cmd);;Shortcuts (*.lnk);;All Files (*.*)",
            # Return the .lnk itself; otherwise Windows returns its target .exe and the arguments are lost
            options=QFileDialog.Option.DontResolveSymlinks
        )
        if not file_path:
            return

        gplay_info = google_play.read_shortcut(file_path)
        if gplay_info:
            if google_play.add_to_library(self.db, gplay_info):
                self.load_games_to_ui()
                self.check_missing_covers()
            else:
                QMessageBox.information(self, "มีอยู่ในคลังแล้ว", f"'{gplay_info['name']}' มีอยู่ในคลังแล้ว")
            return

        path_obj = Path(file_path)
        if path_obj.suffix.lower() == ".lnk":
            item_title = path_obj.stem
            target_exe, launch_args, work_dir = self.resolve_shortcut(file_path)
            folder_path = work_dir if work_dir and os.path.exists(work_dir) else os.path.dirname(target_exe)
            clean_title = item_title if is_software else (scanner.clean_game_name(item_title) or item_title)
            game = self.db.add_game(
                name=clean_title,
                exe_path=target_exe or file_path,
                folder_path=folder_path or os.path.dirname(file_path),
                is_software=is_software,
                item_type="software" if is_software else "game"
            )
            self.db.update_game(game["id"], lnk_path=file_path, launch_args=launch_args)
        else:
            folder_path = str(path_obj.parent)
            folder_name = path_obj.parent.name
            if is_software:
                clean_title = path_obj.stem
            else:
                if folder_name.lower() in ('bin', 'binaries', 'win64', 'x64', 'release', 'build', 'shipping', 'client'):
                    parent_name = path_obj.parent.parent.name
                    clean_title = scanner.clean_game_name(parent_name)
                else:
                    clean_title = scanner.clean_game_name(folder_name)
                if not clean_title or len(clean_title) < 2:
                    clean_title = scanner.clean_game_name(path_obj.stem) or path_obj.stem

            game = self.db.add_game(
                name=clean_title,
                exe_path=str(path_obj),
                folder_path=folder_path,
                is_software=is_software,
                item_type="software" if is_software else "game"
            )

        if not is_software and folder_path and os.path.exists(folder_path):
            self.db.add_monitored_folder(folder_path)

        self.load_games_to_ui()
        if not is_software:
            self.check_missing_covers()

    def import_google_play_games(self):
        """Adds every game installed through Google Play Games that is not in the library yet."""
        found = google_play.find_installed_games()
        added = [g for g in (google_play.add_to_library(self.db, info) for info in found) if g]
        if added:
            self.load_games_to_ui()
            self.check_missing_covers()
            names = "\n".join(f"• {g['name']}" for g in added)
            QMessageBox.information(self, "Google Play Games", f"เพิ่มเกมใหม่ {len(added)} เกม:\n\n{names}")
        elif found:
            QMessageBox.information(self, "Google Play Games", f"เกมที่พบทั้งหมด {len(found)} เกม มีอยู่ในคลังแล้ว")
        else:
            QMessageBox.information(
                self, "Google Play Games",
                "ไม่พบเกมจาก Google Play Games ในเครื่อง\n\n"
                "ถ้าติดตั้งเกมไว้แล้ว ให้สร้าง Shortcut ของเกมไว้บน Desktop จากในแอป Google Play Games "
                "แล้วลากมาวางในหน้าต่างนี้ หรือกดนำเข้าอีกครั้ง"
            )

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QtGui.QDropEvent):
        urls = event.mimeData().urls()
        if not urls:
            return
        event.acceptProposedAction()
        file_paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        self.handle_dropped_files(file_paths)

    def resolve_shortcut(self, lnk_path: str):
        """Resolves .lnk shortcut to target executable, arguments, and working directory."""
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            sc = shell.CreateShortcut(lnk_path)
            return sc.TargetPath, sc.Arguments, sc.WorkingDirectory
        except Exception as e:
            print(f"Error resolving shortcut {lnk_path}: {e}")
            return lnk_path, "", os.path.dirname(lnk_path)

    def handle_dropped_files(self, file_paths: List[str]):
        is_software_tab = (self.current_filter_category == "software")
        added_items = []
        already_known_names = []

        for path in file_paths:
            if not os.path.exists(path):
                continue

            # Case 0: Google Play Games shortcut (target is a link, not a file)
            gplay_info = google_play.read_shortcut(path)
            if gplay_info:
                item = google_play.add_to_library(self.db, gplay_info)
                if item:
                    added_items.append(item)
                else:
                    already_known_names.append(gplay_info["name"])
                continue

            path_obj = Path(path)
            # Case 1: Windows Shortcut (.lnk)
            if path_obj.suffix.lower() == ".lnk":
                item_title = path_obj.stem
                target_exe, launch_args, work_dir = self.resolve_shortcut(path)
                folder_path = work_dir if work_dir and os.path.exists(work_dir) else os.path.dirname(target_exe)
                clean_title = item_title if is_software_tab else (scanner.clean_game_name(item_title) or item_title)

                if self.db.is_game_known(exe_path=target_exe or path, folder_path=folder_path, include_ignored=False):
                    already_known_names.append(clean_title)
                    continue

                item = self.db.add_game(
                    name=clean_title,
                    exe_path=target_exe or path,
                    folder_path=folder_path or os.path.dirname(path),
                    is_software=is_software_tab,
                    item_type="software" if is_software_tab else "game"
                )
                self.db.update_game(item["id"], lnk_path=path, launch_args=launch_args)
                if not is_software_tab and folder_path and os.path.exists(folder_path):
                    self.db.add_monitored_folder(folder_path)
                added_items.append(item)

            # Case 2: Direct .exe, .bat, .cmd
            elif path_obj.suffix.lower() in (".exe", ".bat", ".cmd"):
                folder_path = str(path_obj.parent)
                folder_name = path_obj.parent.name
                if is_software_tab:
                    clean_title = path_obj.stem
                else:
                    if folder_name.lower() in ('bin', 'binaries', 'win64', 'x64', 'release', 'build', 'shipping', 'client'):
                        parent_name = path_obj.parent.parent.name
                        clean_title = scanner.clean_game_name(parent_name)
                    else:
                        clean_title = scanner.clean_game_name(folder_name)

                    if not clean_title or len(clean_title) < 2:
                        clean_title = scanner.clean_game_name(path_obj.stem) or path_obj.stem

                if self.db.is_game_known(exe_path=str(path_obj), folder_path=folder_path, include_ignored=False):
                    already_known_names.append(clean_title)
                    continue

                item = self.db.add_game(
                    name=clean_title,
                    exe_path=str(path_obj),
                    folder_path=folder_path,
                    is_software=is_software_tab,
                    item_type="software" if is_software_tab else "game"
                )
                if not is_software_tab:
                    self.db.add_monitored_folder(folder_path)
                added_items.append(item)

            # Case 3: Folder dropped (Library Root or Single Game/Software)
            elif os.path.isdir(path):
                # 3.1 Check if this folder is a Library collection root (e.g. SteamLibrary, steamapps/common, Epic Games, GOG Games, or multi-game folder)
                path_name_lower = os.path.basename(path.rstrip('\\/')).lower()
                has_steamapps = os.path.exists(os.path.join(path, "steamapps")) or os.path.exists(os.path.join(path, "common"))
                is_known_library_name = any(kw in path_name_lower for kw in [
                    "steam", "steamlibrary", "steamapps", "common", "epic", "ubisoft", "gog", "riot", "ea desktop", "games"
                ])

                try:
                    dir_entries = os.listdir(path)
                    subdirs = [d for d in dir_entries if os.path.isdir(os.path.join(path, d)) and d.lower() not in scanner.IGNORED_DIRS and not d.startswith('$')]
                    root_has_exe = any(f.lower().endswith('.exe') for f in dir_entries if os.path.isfile(os.path.join(path, f)))
                except Exception:
                    subdirs = []
                    root_has_exe = False

                is_library_folder = False
                scan_target = path
                if has_steamapps:
                    is_library_folder = True
                    if os.path.exists(os.path.join(path, "steamapps", "common")):
                        scan_target = os.path.join(path, "steamapps", "common")
                    elif os.path.exists(os.path.join(path, "common")):
                        scan_target = os.path.join(path, "common")
                elif (is_known_library_name or len(subdirs) >= 2) and not root_has_exe:
                    is_library_folder = True

                if is_library_folder and not is_software_tab:
                    # User dropped a whole game library collection!
                    self.db.add_monitored_folder(scan_target)
                    folder_display_name = os.path.basename(scan_target) or scan_target
                    self.start_scan(scan_target)
                    return

                # 3.2 Single Game or Software Folder
                res = scanner.find_game_executable_in_folder(path)
                if res:
                    exe_path, game_title = res
                    if self.db.is_game_known(exe_path=exe_path, folder_path=path, include_ignored=False):
                        already_known_names.append(game_title)
                        continue

                    item = self.db.add_game(
                        name=game_title,
                        exe_path=exe_path,
                        folder_path=path,
                        is_software=is_software_tab,
                        item_type="software" if is_software_tab else "game"
                    )
                    if not is_software_tab:
                        self.db.add_monitored_folder(path)
                    added_items.append(item)
                else:
                    folder_display_name = os.path.basename(path.rstrip('\\/')) or path
                    already_known_names.append(folder_display_name)

        if not added_items and already_known_names:
            names = ", ".join(f"'{n}'" for n in already_known_names[:3])
            if len(already_known_names) > 3:
                names += f" และอีก {len(already_known_names) - 3} รายการ"
            item_type_label = "โปรแกรม" if is_software_tab else "โฟลเดอร์หรือเกม"
            QMessageBox.information(
                self, "มีอยู่ในคลังแล้ว",
                f"{item_type_label} {names} มีอยู่ในคลังครบหมดแล้ว (ไม่จำเป็นต้องเพิ่มซ้ำ)"
            )
            return

        if added_items:
            self.load_games_to_ui()
            # Background fetch covers for newly dropped non-software games only
            games_to_fetch = [g for g in added_items if not (g.get("is_software") or g.get("item_type") == "software")]
            if games_to_fetch:
                if self.cover_thread and self.cover_thread.isRunning():
                    self.cover_thread.cancel()
                self.cover_thread = CoverFetchWorker(games_to_fetch)
                self.cover_thread.cover_downloaded.connect(self.on_cover_downloaded)
                self.cover_thread.start()

            names = ", ".join(f"'{g['name']}'" for g in added_items[:3])
            if len(added_items) > 3:
                names += f" and {len(added_items) - 3} more"

            extra_info = ""
            if already_known_names:
                extra_info = f"\n(ส่วนอีก {len(already_known_names)} รายการ มีอยู่ในคลังเรียบร้อยแล้ว)"

            if is_software_tab:
                QMessageBox.information(
                    self, "Software Added",
                    f"เพิ่มโปรแกรม {names} เข้าสู่คลัง Software เรียบร้อยแล้ว!{extra_info}"
                )
            else:
                QMessageBox.information(
                    self, "Game Added",
                    f"เพิ่มเกม {names} เข้าสู่คลัง GameVault เรียบร้อยแล้ว!{extra_info}\n(ระบบกำลังค้นหาและดึงภาพปกในพื้นหลัง)"
                )

    def load_games_to_ui(self):
        all_games = self.db.get_all_games()
        current_ids = {g["id"] for g in all_games}

        # Remove deleted game cards
        for gid in list(self.card_widgets.keys()):
            if gid not in current_ids:
                card = self.card_widgets.pop(gid)
                card.setParent(None)
                card.deleteLater()

        # Create or update GameCard for every single game in library
        for game in all_games:
            gid = game["id"]
            if gid not in self.card_widgets:
                card = GameCard(game, db=self.db, card_width=self.card_size, parent=self.grid_container)
                card.clicked.connect(self.open_game_details)
                card.play_requested.connect(self.launch_game)
                card.action_requested.connect(self.handle_card_action)
                self.card_widgets[gid] = card
            else:
                self.card_widgets[gid].game = game
                self.card_widgets[gid].update_badges()

        self.rearrange_grid()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Fast path: dynamically update grid margins and check if re-pack or resizing is needed
        viewport_w = self.scroll_area.viewport().width()
        if viewport_w < 300:
            viewport_w = max(300, self.width() - 32)

        spacing = 14
        base_size = max(120, getattr(self, "card_size", 185))
        side_pad = 14
        usable_w = max(280, viewport_w - (side_pad * 2))
        cols = max(1, (usable_w + spacing) // (base_size + spacing))
        effective_card_width = max(120, (usable_w - (cols - 1) * spacing) // cols)

        last_cols = getattr(self, "_last_rendered_columns", None)
        last_card_w = getattr(self, "_last_rendered_card_w", None)
        if last_cols == cols and self.grid_layout.count() > 0:
            total_grid_w = cols * effective_card_width + (cols - 1) * spacing
            side_margin = max(side_pad, (viewport_w - total_grid_w) // 2)
            self.grid_layout.setContentsMargins(side_margin, 6, side_margin, 16)
            if last_card_w is not None and abs(last_card_w - effective_card_width) >= 4:
                self.resize_debounce_timer.start(50)
        else:
            # Column count boundary crossed or initial layout: debounce re-pack slightly
            self.resize_debounce_timer.start(50)

    def showEvent(self, event):
        super().showEvent(event)
        QtCore.QTimer.singleShot(60, lambda: self.rearrange_grid(update_tabs=False))

    def hideEvent(self, event):
        super().hideEvent(event)
        # Hidden to System Tray: give unused memory back to Windows once things settle
        QtCore.QTimer.singleShot(1500, self._trim_memory_if_hidden)

    def _trim_memory_if_hidden(self):
        if not self.isVisible():
            trim_process_memory()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.ActivationChange and self.isActiveWindow():
            QtCore.QTimer.singleShot(250, self.check_steam_status_silent)

    def rearrange_grid(self, update_tabs: bool = True):
        all_games = self.db.get_all_games()
        if update_tabs:
            self.update_tab_styles()

        filtered_games = self.get_filtered_games()
        filter_text = self.search_input.text().strip().lower()

        # ---------------- Responsive Dynamic Grid Calculation ----------------
        viewport_w = self.scroll_area.viewport().width()
        if viewport_w < 300:
            viewport_w = max(300, self.width() - 32)

        spacing = 14
        base_size = max(120, self.card_size)
        side_pad = 14

        usable_w = max(280, viewport_w - (side_pad * 2))
        columns = max(1, (usable_w + spacing) // (base_size + spacing))
        # Responsive card sizing: expand cards to fit the window frame edge-to-edge
        effective_card_width = max(120, (usable_w - (columns - 1) * spacing) // columns)

        total_grid_w = columns * effective_card_width + (columns - 1) * spacing
        side_margin = max(side_pad, (viewport_w - total_grid_w) // 2)
        self.grid_layout.setContentsMargins(side_margin, 6, side_margin, 16)

        # Ensure column slots have equal minimum width
        prev_cols = getattr(self, "_last_rendered_columns", 0) or 0
        for c_idx in range(max(columns, prev_cols)):
            self.grid_layout.setColumnMinimumWidth(c_idx, effective_card_width if c_idx < columns else 0)

        # Fast path: if column count, card width, category, filter text, and card size haven't changed,
        # cards are already in exact positions and only margins needed updating!
        last_cols = getattr(self, "_last_rendered_columns", None)
        last_card_w = getattr(self, "_last_rendered_card_w", None)
        last_cat = getattr(self, "_last_rendered_category", None)
        last_filter = getattr(self, "_last_rendered_filter", None)
        last_size = getattr(self, "_last_rendered_card_size", None)
        last_count = getattr(self, "_last_rendered_count", None)

        if (last_cols == columns and
            last_card_w == effective_card_width and
            last_cat == self.current_filter_category and
            last_filter == filter_text and
            last_size == base_size and
            last_count == len(filtered_games) and
            self.grid_layout.count() > 0):
            return

        # Disable container updates while altering layout to eliminate UI stutter and repaint lag
        self.grid_container.setUpdatesEnabled(False)
        try:
            # Remove all items currently in grid_layout (clean slate, cards preserved, headers deleted)
            while self.grid_layout.count() > 0:
                item = self.grid_layout.takeAt(0)
                w = item.widget()
                if w:
                    if isinstance(w, LibrarySectionHeader):
                        w.deleteLater()
                    else:
                        w.setVisible(False)

            # Separate into installed and uninstalled lists
            installed_list = []
            uninstalled_list = []
            for game in filtered_games:
                if filter_text and filter_text not in game["name"].lower():
                    card = self.card_widgets.get(game["id"])
                    if card:
                        card.setVisible(False)
                    continue

                if bool(game.get("is_installed", True)):
                    installed_list.append(game)
                else:
                    uninstalled_list.append(game)

            has_sections = (len(uninstalled_list) > 0 and self.current_filter_category == "steam")
            is_collapsed = getattr(self, "uninstalled_steam_collapsed", False)
            visible_count = len(installed_list) + (len(uninstalled_list) if not is_collapsed else 0)

            current_row = 0

            # 1. Section 1: Installed Games Header
            if has_sections and len(installed_list) > 0:
                header_inst = LibrarySectionHeader(
                    "เกมที่ติดตั้งในเครื่อง",
                    "พร้อมเปิดเล่นได้ทันที",
                    len(installed_list),
                    is_installed=True,
                    parent=self.grid_container
                )
                self.grid_layout.addWidget(header_inst, current_row, 0, 1, columns)
                header_inst.setVisible(True)
                current_row += 1

            # 2. Place Installed Cards
            for idx, game in enumerate(installed_list):
                card = self.card_widgets.get(game["id"])
                if not card:
                    card = GameCard(game, db=self.db, card_width=effective_card_width, parent=self.grid_container)
                    card.clicked.connect(self.open_game_details)
                    card.play_requested.connect(self.launch_game)
                    card.action_requested.connect(self.handle_card_action)
                    self.card_widgets[game["id"]] = card
                else:
                    if abs(card.card_width - effective_card_width) >= 2:
                        card.set_card_size(effective_card_width)

                r = current_row + (idx // columns)
                c = idx % columns
                self.grid_layout.addWidget(card, r, c)
                card.setVisible(True)

            if installed_list:
                current_row += (len(installed_list) + columns - 1) // columns

            # 3. Section 2: Uninstalled Steam Games Header
            if has_sections:
                header_uninst = LibrarySectionHeader(
                    "คลังเกม Steam ที่ยังไม่ได้ติดตั้ง",
                    "คลิกที่การ์ดเพื่อสั่งติดตั้งลงเครื่องผ่าน Steam ได้ทันที",
                    len(uninstalled_list),
                    is_installed=False,
                    is_collapsible=True,
                    is_collapsed=is_collapsed,
                    parent=self.grid_container
                )
                header_uninst.toggled.connect(self.toggle_uninstalled_steam)
                self.grid_layout.addWidget(header_uninst, current_row, 0, 1, columns)
                header_uninst.setVisible(True)
                current_row += 1

                if not is_collapsed:
                    for idx, game in enumerate(uninstalled_list):
                        card = self.card_widgets.get(game["id"])
                        if not card:
                            card = GameCard(game, db=self.db, card_width=effective_card_width, parent=self.grid_container)
                            card.clicked.connect(self.open_game_details)
                            card.play_requested.connect(self.launch_game)
                            card.action_requested.connect(self.handle_card_action)
                            self.card_widgets[game["id"]] = card
                        else:
                            if abs(card.card_width - effective_card_width) >= 2:
                                card.set_card_size(effective_card_width)

                        r = current_row + (idx // columns)
                        c = idx % columns
                        self.grid_layout.addWidget(card, r, c)
                        card.setVisible(True)
                else:
                    for game in uninstalled_list:
                        card = self.card_widgets.get(game["id"])
                        if card:
                            card.setVisible(False)

            if visible_count == 0:
                self.scroll_area.setVisible(False)
                self.empty_widget.setVisible(True)
                self.empty_icon.setPixmap(QPixmap())
                if filter_text:
                    self.empty_icon.setText("🔍")
                    self.empty_title.setText(f"No results for '{filter_text}'")
                    self.empty_desc.setText("Try searching with a different game/software title or keyword.")
                elif self.current_filter_category == "favorite":
                    self.empty_icon.setText("⭐")
                    self.empty_title.setText("No favorite items yet")
                    self.empty_desc.setText("Click the star ☆ on any card or right-click to pin your favorite items here!")
                elif self.current_filter_category == "software":
                    self.empty_icon.setText("💻")
                    self.empty_title.setText("ยังไม่มีโปรแกรมหรือ Software ในคลัง")
                    self.empty_desc.setText("ลากไฟล์ .exe หรือ Shortcut (.lnk) ของโปรแกรมมาวางที่นี่ได้ทันที\nหรือกดปุ่ม ➕ Add ด้านบนแล้วเลือก 'เพิ่มโปรแกรม' ได้เลยครับ")
                elif self.current_filter_category == "steam":
                    pix = get_platform_pixmap("steam", 56, 56)
                    if not pix.isNull():
                        self.empty_icon.setPixmap(pix)
                    else:
                        self.empty_icon.setText("🎮")
                    self.empty_title.setText("No Steam games detected")
                    self.empty_desc.setText("Games inside SteamLibrary / steamapps folders will appear here.")
                elif self.current_filter_category == "other":
                    self.empty_icon.setText("📁")
                    self.empty_title.setText("No Non-Steam games detected")
                    self.empty_desc.setText("Games outside SteamLibrary folders will appear here.")
                else:
                    self.empty_icon.setText("🎮")
                    self.empty_title.setText("No games in your library yet")
                    self.empty_desc.setText("Select a drive or folder above and click 'Scan Drive' to detect games,\nor drag & drop any game executable / BlueStacks shortcut here!")
            else:
                self.scroll_area.setVisible(True)
                self.empty_widget.setVisible(False)

            if self.current_filter_category == "software":
                sw_total = sum(1 for g in all_games if g.get("is_software") or g.get("item_type") == "software")
                self.count_badge.setText(f"{visible_count} / {sw_total} Software")
            elif self.current_filter_category == "steam":
                hide_demos = self.db.get_setting("hide_steam_demos", True) if self.db else True
                steam_games = [
                    g for g in all_games
                    if not (g.get("is_software") or g.get("item_type") == "software")
                    and not (hide_demos and is_game_demo_or_playtest(g))
                    and get_game_platform(g) == "steam"
                ]
                inst_total = sum(1 for g in steam_games if bool(g.get("is_installed", True)))
                uninst_total = len(steam_games) - inst_total
                if uninst_total > 0:
                    self.count_badge.setText(f"💾 {inst_total} ติดตั้ง · ☁️ {uninst_total} ในคลัง")
                else:
                    self.count_badge.setText(f"{visible_count} / {len(steam_games)} Games")
            else:
                hide_demos = self.db.get_setting("hide_steam_demos", True) if self.db else True
                valid_games = [
                    g for g in all_games
                    if not (g.get("is_software") or g.get("item_type") == "software")
                    and not (hide_demos and is_game_demo_or_playtest(g))
                    and bool(g.get("is_installed", True))
                ]
                self.count_badge.setText(f"{visible_count} / {len(valid_games)} Games")

            self._last_rendered_columns = columns
            self._last_rendered_card_w = effective_card_width
            self._last_rendered_category = self.current_filter_category
            self._last_rendered_filter = filter_text
            self._last_rendered_card_size = base_size
            self._last_rendered_count = len(filtered_games)
        finally:
            self.grid_container.setUpdatesEnabled(True)

    def toggle_uninstalled_steam(self):
        self.uninstalled_steam_collapsed = not getattr(self, "uninstalled_steam_collapsed", False)
        self.rearrange_grid(update_tabs=False)

    def filter_games(self, text: str):
        # Debounced search trigger for instant 60+ FPS smooth typing without stutter
        self.search_timer.start()

    def check_missing_covers(self):
        games = self.db.get_all_games()
        missing = []
        for g in games:
            cpath = g.get("cover_path")
            if not cpath or not os.path.exists(cpath):
                missing.append(g)

        if missing:
            if self.cover_thread and self.cover_thread.isRunning():
                self.cover_thread.cancel()
            self.cover_thread = CoverFetchWorker(missing)
            self.cover_thread.cover_downloaded.connect(self.on_cover_downloaded)
            self.cover_thread.start()

    def on_cover_downloaded(self, game_id: str, cover_path: str, details: dict):
        clear_cover_cache(cover_path)
        updates = {"cover_path": cover_path}
        if details:
            updates["appid"] = details.get("appid")
            updates["description"] = details.get("short_description", "")
            updates["genres"] = details.get("genres", "")
            updates["release_date"] = details.get("release_date", "")
            updates["developers"] = details.get("developers", "")
            updates["screenshots"] = details.get("screenshots", [])
            updates["screenshots_full"] = details.get("screenshots_full", [])
            updates["steam_url"] = details.get("steam_url", "")
            cover_fetcher.cache_game_screenshots(game_id, details.get("screenshots", []), self.db.covers_dir)

        self.db.update_game(game_id, **updates)
        card = self.card_widgets.get(game_id)
        if card:
            card.refresh_cover()

    def open_game_details(self, game: Dict):
        # Fresh read from db
        fresh_game = self.db.get_game(game["id"]) or game
        dlg = GameDetailDialog(
            game=fresh_game,
            db=self.db,
            on_update_callback=self.on_game_updated,
            on_play_callback=self.launch_game,
            parent=self
        )
        exec_dialog(dlg)

    def on_game_updated(self, game_id: str):
        fresh_game = self.db.get_game(game_id)
        if fresh_game and fresh_game.get("cover_path"):
            clear_cover_cache(fresh_game.get("cover_path"))
        card = self.card_widgets.get(game_id)
        if card and fresh_game:
            card.game = fresh_game
            card.refresh_cover()
            card.apply_border_style()
            card.update_badges()
            # Update title in card
            metrics = card.title_label.fontMetrics()
            elided = metrics.elidedText(fresh_game["name"], Qt.TextElideMode.ElideRight, card.card_width - 15)
            card.title_label.setText(elided)
        self.update_tab_styles()

    def launch_game(self, game: Dict, force_direct_exe: bool = False):
        exe_path = game.get("exe_path")

        # Google Play Games: the link starts the game itself, skipping the Play Games library page
        if google_play.is_google_play_game(game):
            if not google_play.is_client_installed():
                QMessageBox.warning(self, "Google Play Games", "ไม่พบ Google Play Games ในเครื่อง กรุณาติดตั้งก่อนเปิดเกมนี้")
                return
            try:
                os.startfile(exe_path)
                self.db.record_play(game["id"])
            except OSError as e:
                QMessageBox.warning(self, "Launch Error", f"เปิดเกมผ่าน Google Play Games ไม่สำเร็จ:\n{e}")
            return

        ext = os.path.splitext(exe_path)[1].lower() if exe_path else ""
        has_valid_exe = bool(exe_path and os.path.exists(exe_path))
        is_steam = is_steam_game(game)
        appid = game.get("appid")
        try:
            aid_int = int(appid) if appid else None
        except (ValueError, TypeError):
            aid_int = None

        # 0. If game is an uninstalled Steam game (belonging to Steam and NO valid executable exists on disk)
        if is_steam and not has_valid_exe and not bool(game.get("is_installed", False)):
            if aid_int:
                try:
                    os.startfile(f"steam://install/{aid_int}")
                    return
                except Exception as e:
                    QMessageBox.warning(self, "Steam Error", f"ไม่สามารถเปิดคำสั่งติดตั้ง Steam ได้:\n{e}")
                    return

        # 1. If game was added via shortcut (.lnk), only launch lnk if exe_path is not an explicit custom script (.bat/.cmd)
        if ext not in ('.bat', '.cmd') and not force_direct_exe:
            lnk_path = game.get("lnk_path")
            if lnk_path and os.path.exists(lnk_path):
                try:
                    os.startfile(lnk_path)
                    self.db.record_play(game["id"])
                    return
                except Exception:
                    pass

        # 2. Steam Game Launch Handling:
        # ONLY if the game is ACTUALLY a Steam game (installed in SteamLibrary / steamapps or source is steam):
        # And not a custom script (.bat/.cmd) and not explicitly requested force_direct_exe:
        if is_steam and aid_int and ext not in ('.bat', '.cmd') and not force_direct_exe:
            try:
                os.startfile(f"steam://rungameid/{aid_int}")
                self.db.record_play(game["id"])
                return
            except Exception as e:
                print(f"[launch_game] steam://rungameid/{aid_int} failed: {e}, falling back to direct exe")

        # 3. For ALL non-Steam games (or if force_direct_exe or fallback):
        if not exe_path or not os.path.exists(exe_path):
            QMessageBox.critical(
                self, "Error", f"Executable / Target not found:\n{exe_path}\nPlease re-assign executable path."
            )
            return

        folder = game.get("folder_path") or os.path.dirname(exe_path)
        launch_args = game.get("launch_args", "")
        # If no custom launch_args in GameVault and it's a Steam game, auto-inject Steam LaunchOptions
        if not launch_args and is_steam and aid_int:
            try:
                import steam_sync
                steam_opts = steam_sync.get_steam_launch_options(aid_int)
                if steam_opts:
                    launch_args = steam_opts
            except Exception:
                pass
        ext = os.path.splitext(exe_path)[1].lower()

        try:
            if ext in ('.bat', '.cmd'):
                # Batch scripts: execute with shell=True and working directory set to folder
                if launch_args:
                    subprocess.Popen(f'"{exe_path}" {launch_args}', cwd=folder, shell=True)
                else:
                    subprocess.Popen(f'"{exe_path}"', cwd=folder, shell=True)
            elif ext in ('.lnk', '.url'):
                os.startfile(exe_path)
            else:
                cmd = [exe_path]
                if launch_args:
                    import shlex
                    try:
                        cmd.extend(shlex.split(launch_args))
                    except Exception:
                        cmd.append(launch_args)
                try:
                    subprocess.Popen(cmd, cwd=folder, shell=False)
                except OSError:
                    # Fallback for non-standard executables, scripts, or associated files
                    if not launch_args:
                        os.startfile(exe_path)
                    else:
                        subprocess.Popen(f'"{exe_path}" {launch_args}', cwd=folder, shell=True)

            self.db.record_play(game["id"])
        except Exception as e:
            QMessageBox.warning(
                self,
                "Launch Error",
                f"Failed to launch:\n{str(e)}\n\nTry running GameVault as Administrator if the application requires elevated permissions."
            )

    def handle_card_action(self, action: str, game: Dict):
        if action == "launch_direct_exe":
            self.launch_game(game, force_direct_exe=True)

        elif action == "toggle_favorite":
            new_fav = self.db.toggle_favorite(game["id"])
            game["is_favorite"] = new_fav
            self.on_game_updated(game["id"])
            self.rearrange_grid()

        elif action == "toggle_type":
            is_sw = bool(game.get("is_software") or game.get("item_type") == "software")
            new_is_sw = not is_sw
            new_type = "software" if new_is_sw else "game"
            self.db.update_game(game["id"], is_software=new_is_sw, item_type=new_type)
            game["is_software"] = new_is_sw
            game["item_type"] = new_type
            self.on_game_updated(game["id"])
            self.rearrange_grid()

        elif action.startswith("set_border_color:"):
            color = action.split(":", 1)[1]
            if color == "None" or not color:
                color = None
            self.db.update_game(game["id"], border_color=color)
            game["border_color"] = color
            self.on_game_updated(game["id"])

        elif action.startswith("set_platform:"):
            target_plat = action.split(":", 1)[1]
            if target_plat == "auto":
                target_plat = None
            self.db.update_game(game["id"], platform=target_plat)
            game["platform"] = target_plat
            self.on_game_updated(game["id"])
            self.rearrange_grid()

        elif action == "choose_border_color":
            dlg = BorderColorDialog(game.get("border_color"), game_name=game["name"], db=self.db, parent=self)
            if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
                self.db.update_game(game["id"], border_color=dlg.selected_color)
                game["border_color"] = dlg.selected_color
                self.on_game_updated(game["id"])

        elif action == "upload_cover":
            file_path, _ = QFileDialog.getOpenFileName(
                self, "Choose Cover Image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
            )
            if file_path:
                dest = game.get("cover_path") or os.path.join(self.db.covers_dir, f"{game['id']}.jpg")
                game["cover_path"] = dest
                if cover_fetcher.save_custom_cover(file_path, dest):
                    self.db.update_game(game["id"], cover_path=dest)
                    self.on_game_updated(game["id"])

        elif action == "search_cover":
            try:
                dest = game.get("cover_path") or os.path.join(self.db.covers_dir, f"{game['id']}.jpg")
                game["cover_path"] = dest

                dlg = OnlineCoverDialog(game["name"], target_cover_path=dest, db=self.db, parent=self)
                if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
                    if dlg.custom_image_applied:
                        self.db.update_game(game["id"], cover_path=dest)
                        self.on_game_updated(game["id"])
                        QMessageBox.information(self, "Success", "Custom web cover downloaded, resized to 600x900, and applied successfully!")
                    elif dlg.selected_appid:
                        cover_fetcher.download_steam_cover(dlg.selected_appid, dest)

                        updates = {"appid": dlg.selected_appid, "cover_path": dest}
                        details = dlg.selected_details
                        if details:
                            updates["description"] = details.get("short_description", "")
                            updates["genres"] = details.get("genres", "")
                            updates["release_date"] = details.get("release_date", "")
                            updates["developers"] = details.get("developers", "")
                            updates["screenshots"] = details.get("screenshots", [])
                            updates["screenshots_full"] = details.get("screenshots_full", [])
                            updates["steam_url"] = details.get("steam_url", "")
                            cover_fetcher.cache_game_screenshots(game["id"], details.get("screenshots", []), self.db.covers_dir)

                        self.db.update_game(game["id"], **updates)
                        self.on_game_updated(game["id"])
            except Exception as e:
                print(f"[handle_card_action:search_cover] Error: {e}")
                QMessageBox.critical(self, "Error", f"Failed to search/apply cover:\n{e}")

        elif action == "refresh_steam":
            try:
                dest = game.get("cover_path") or os.path.join(self.db.covers_dir, f"{game['id']}.jpg")
                details = cover_fetcher.fetch_cover_for_game(game["name"], dest)
                if details and isinstance(details, dict) and details.get("appid"):
                    updates = {
                        "appid": details["appid"],
                        "cover_path": dest,
                        "description": details.get("short_description", ""),
                        "genres": details.get("genres", ""),
                        "release_date": details.get("release_date", ""),
                        "developers": details.get("developers", ""),
                        "screenshots": details.get("screenshots", []),
                        "screenshots_full": details.get("screenshots_full", []),
                        "steam_url": details.get("steam_url", "")
                    }
                    cover_fetcher.cache_game_screenshots(game["id"], details.get("screenshots", []), self.db.covers_dir)
                    self.db.update_game(game["id"], **updates)
                    self.on_game_updated(game["id"])
                    QMessageBox.information(self, "Updated", f"Steam metadata updated for '{game['name']}'!")
                else:
                    QMessageBox.information(
                        self, "Notice", f"Could not find exact Steam match for '{game['name']}'. Please use Search Cover to pick manually."
                    )
            except Exception as e:
                print(f"[handle_card_action:refresh_steam] Error: {e}")
                QMessageBox.critical(self, "Error", f"Failed to refresh Steam metadata:\n{e}")

        elif action == "rename":
            is_sw = bool(game.get("is_software") or game.get("item_type") == "software")
            dialog_title = "Rename Software" if is_sw else "Rename Game"
            prompt_label = "Enter new software name:" if is_sw else "Enter new game title:"
            new_name, ok = QtWidgets.QInputDialog.getText(
                self, dialog_title, prompt_label, text=game["name"]
            )
            if ok and new_name.strip():
                clean_new = new_name.strip()
                self.db.update_game(game["id"], name=clean_new)
                game["name"] = clean_new
                self.on_game_updated(game["id"])

                if not is_sw:
                    prompt = QMessageBox.question(
                        self, "Search Cover",
                        f"Would you like to auto-fetch new cover & info from Steam for '{clean_new}'?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                    )
                    if prompt == QMessageBox.StandardButton.Yes:
                        self.handle_card_action("refresh_steam", game)

        elif action == "change_exe":
            dlg = ChangeExeDialog(game, self)
            if exec_dialog(dlg) == QDialog.DialogCode.Accepted and dlg.selected_exe:
                new_exe = dlg.selected_exe
                updates = {"exe_path": new_exe}
                if new_exe.lower().endswith(".lnk"):
                    target_exe, launch_args, work_dir = self.resolve_shortcut(new_exe)
                    folder = work_dir if work_dir and os.path.exists(work_dir) else os.path.dirname(target_exe)
                    updates["lnk_path"] = new_exe
                    updates["launch_args"] = launch_args
                    if folder:
                        updates["folder_path"] = folder
                else:
                    updates["lnk_path"] = None
                    updates["folder_path"] = os.path.dirname(new_exe)

                game.update(updates)
                self.db.update_game(game["id"], **updates)
                self.on_game_updated(game["id"])
                QMessageBox.information(self, "Updated", f"Target executable / script updated to:\n{new_exe}")

        elif action == "open_dir":
            folder = game.get("folder_path") or os.path.dirname(game["exe_path"])
            if os.path.exists(folder):
                os.startfile(folder)

        elif action == "remove":
            confirm = QMessageBox.question(
                self,
                "Remove Game",
                f"Remove '{game['name']}' from library?\n(This will not delete your game files).",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if confirm == QMessageBox.StandardButton.Yes:
                self.db.remove_game(game["id"])
                self.load_games_to_ui()

        elif action == "delete_from_disk":
            self.delete_game_from_disk(game)

    def delete_game_from_disk(self, game: Dict):
        """Deletes a Local game's whole install folder from disk, after explicit confirmation."""
        import game_files

        if getattr(self, "_delete_worker", None) is not None and self._delete_worker.isRunning():
            QMessageBox.information(self, "กำลังลบเกมอื่นอยู่", "กรุณารอให้การลบเกมก่อนหน้าเสร็จก่อนครับ")
            return

        monitored = self.db.get_setting("monitored_folders", []) or []
        folder, reason = game_files.resolve_game_folder(game, self.db.get_all_games(), monitored, str(get_app_dir()))
        if not folder:
            QMessageBox.warning(self, "ลบเกมออกจากเครื่องไม่ได้", reason)
            return

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            total_bytes, file_count = game_files.folder_stats(folder)
        finally:
            QApplication.restoreOverrideCursor()

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("ลบเกมออกจากเครื่อง")
        box.setText(f"ต้องการลบ \"{game['name']}\" ออกจากเครื่องใช่ไหม?")
        box.setInformativeText(
            "จะลบทั้งโฟลเดอร์นี้ออกจากเครื่อง ไม่ใช่แค่เอาออกจากคลัง:\n\n"
            f"📁 {folder}\n"
            f"ขนาด {game_files.format_size(total_bytes)}  ·  {file_count:,} ไฟล์\n\n"
            "ไฟล์เซฟที่อยู่ในโฟลเดอร์นี้จะถูกลบไปด้วย\n"
            "• ย้ายไปถังขยะ: กู้คืนได้จาก Recycle Bin\n"
            "• ลบถาวร: คืนพื้นที่ทันที แต่กู้คืนไม่ได้"
        )
        btn_trash = box.addButton("🗑 ย้ายไปถังขยะ", QMessageBox.ButtonRole.AcceptRole)
        btn_perm = box.addButton("ลบถาวร", QMessageBox.ButtonRole.DestructiveRole)
        btn_cancel = box.addButton("ยกเลิก", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.setEscapeButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        if clicked not in (btn_trash, btn_perm):
            return

        permanent = clicked is btn_perm
        if permanent:
            again = QMessageBox.warning(
                self, "ยืนยันการลบถาวร",
                f"ลบ \"{game['name']}\" แบบถาวร?\n\n{folder}\n\nไฟล์ทั้งหมดจะหายไปและกู้คืนไม่ได้",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if again != QMessageBox.StandardButton.Yes:
                return

        prog = QtWidgets.QProgressDialog(
            f"กำลัง{'ลบ' if permanent else 'ย้ายไปถังขยะ'}: {game['name']}\n{folder}", None, 0, 0, self
        )
        prog.setWindowTitle("กำลังลบเกม")
        prog.setWindowModality(Qt.WindowModality.WindowModal)
        prog.setCancelButton(None)
        prog.setMinimumDuration(0)
        prog.show()

        worker = DeleteFolderWorker(folder, permanent, self)
        self._delete_worker = worker
        worker.done.connect(
            lambda ok, err: self._on_game_folder_deleted(game, folder, permanent, ok, err, prog)
        )
        worker.start()

    def _on_game_folder_deleted(self, game: Dict, folder: str, permanent: bool, ok: bool, err: str, prog):
        prog.close()
        prog.deleteLater()
        worker = getattr(self, "_delete_worker", None)
        if worker is not None:
            worker.wait()
            worker.deleteLater()
            self._delete_worker = None

        if ok or not os.path.exists(folder):
            clear_cover_cache(game.get("cover_path"))
            self.db.remove_game(game["id"], remember_ignored=False)
            self.load_games_to_ui()
            where = "ลบถาวรแล้ว" if permanent else "ย้ายไปถังขยะแล้ว (กู้คืนได้จาก Recycle Bin)"
            QMessageBox.information(self, "ลบเกมเรียบร้อย", f"\"{game['name']}\" {where}")
        else:
            QMessageBox.warning(
                self, "ลบเกมไม่สำเร็จ",
                f"ลบ \"{game['name']}\" ไม่สำเร็จ\n\n{err}\n\nเกมยังอยู่ในคลังเหมือนเดิม"
            )

    def get_appropriate_tray_icon_path(self) -> str:
        """Determines whether to show white or dark tray icon based on settings and Windows taskbar theme."""
        setting_val = self.db.get_setting("tray_icon_theme", "auto") if self.db else "auto"
        if setting_val == "white":
            icon_p = get_asset_path(os.path.join("assets", "tray_icon_dark.png"))
        elif setting_val == "dark":
            icon_p = get_asset_path(os.path.join("assets", "tray_icon_light.png"))
        else:
            is_dark_taskbar = True
            try:
                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
                )
                val, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
                winreg.CloseKey(key)
                is_dark_taskbar = (val == 0)
            except Exception:
                is_dark_taskbar = True
            target = "tray_icon_dark.png" if is_dark_taskbar else "tray_icon_light.png"
            icon_p = get_asset_path(os.path.join("assets", target))
        if not os.path.exists(icon_p):
            icon_p = get_asset_path("icon.png")
        return icon_p

    def update_tray_icon(self):
        """Updates the system tray icon pixmap dynamically according to current theme/settings."""
        if hasattr(self, 'tray_icon') and self.tray_icon:
            p = self.get_appropriate_tray_icon_path()
            if os.path.exists(p):
                self.tray_icon.setIcon(QIcon(p))

    def setup_system_tray(self):
        """Initializes Windows System Tray icon with Steam-style Jump List menu."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        self.tray_icon = QSystemTrayIcon(self)
        self.update_tray_icon()
        self.tray_icon.setToolTip("GameVault - Game & Software Library by MeN9CH")

        self.tray_menu = QMenu()
        self.tray_menu.setStyleSheet(f"""
            QMenu {{
                background-color: {BG_PANEL};
                color: {TEXT_PRIMARY};
                border: 1px solid {BORDER_DEFAULT};
                border-radius: 8px;
                padding: 4px;
                font-family: 'Segoe UI', 'Noto Sans Thai', sans-serif;
            }}
            QMenu::item {{
                padding: 7px 16px;
                border-radius: 5px;
                font-size: 13px;
            }}
            QMenu::item:selected {{
                background-color: {BG_CARD_HOVER};
                color: {ACCENT_BLUE};
            }}
            QMenu::separator {{
                height: 1px;
                background: {BORDER_DEFAULT};
                margin: 4px 6px;
            }}
        """)
        self.tray_menu.aboutToShow.connect(self.populate_tray_menu)
        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.activated.connect(self.on_tray_activated)
        self.tray_icon.show()

    def populate_tray_menu(self):
        """Dynamically populates the System Tray context menu with recent games/software and controls."""
        try:
            import steam_sync
            steam_sync.check_and_update_installed_steam_games(self.db)
        except Exception:
            pass

        self.update_tray_icon()
        self.tray_menu.clear()

        include_software = self.db.get_setting("tray_include_software", False) if self.db else False
        limit = self.db.get_setting("recent_games_limit", 10) if self.db else 10
        two_column_mode = self.db.get_setting("tray_two_column_layout", False) if self.db else False

        if two_column_mode:
            gv_items, steam_items = self.db.get_recently_played_two_columns(limit=limit, include_software=include_software)
            if gv_items or steam_items:
                two_col_act = QWidgetAction(self.tray_menu)
                two_col_act.setDefaultWidget(TrayTwoColumnRecentWidget(
                    gv_items=gv_items,
                    steam_items=steam_items,
                    on_launch_callback=self.launch_game,
                    parent_menu=self.tray_menu
                ))
                self.tray_menu.addAction(two_col_act)
                self.tray_menu.addSeparator()
        else:
            recent_items = self.db.get_recently_played_games(limit=limit, include_software=include_software)
            if recent_items:
                hdr_text = "🎮  รายการล่าสุด (RECENT GAMES & SOFTWARE)" if include_software else "🎮  เกมล่าสุด (RECENT GAMES)"
                hdr_act = QWidgetAction(self.tray_menu)
                hdr_act.setDefaultWidget(TrayHeaderWidget(hdr_text, self.tray_menu))
                self.tray_menu.addAction(hdr_act)

                for g in recent_items:
                    name = g.get("name", "Unknown")
                    disp_name = (name[:26] + "..") if len(name) > 28 else name
                    cover_p = g.get("cover_path")
                    thumb_pix = get_tray_cover_thumbnail(cover_p, width=40, height=30)

                    act = QWidgetAction(self.tray_menu)
                    act_widget = TrayRecentGameWidget(
                        cover_pixmap=thumb_pix,
                        title=disp_name,
                        action=act,
                        on_click=lambda game=g: self.launch_game(game),
                        parent=self.tray_menu
                    )
                    act.setDefaultWidget(act_widget)
                    act.triggered.connect(lambda _, game=g: self.launch_game(game))
                    self.tray_menu.addAction(act)

                self.tray_menu.addSeparator()

        # Section 2: Window Controls (Clean left-aligned with elegant padding)
        act_library = self.tray_menu.addAction("📂  เปิดคลัง GameVault (Library)")
        act_library.triggered.connect(self.show_and_activate)

        act_scan = self.tray_menu.addAction("🔄  สแกนหาเกมใหม่ (Scan)")
        act_scan.triggered.connect(lambda: self.start_monitored_scan(silent=False))

        act_settings = self.tray_menu.addAction("⚙️  การตั้งค่า (Settings)")
        act_settings.triggered.connect(self.open_settings)

        act_donate = self.tray_menu.addAction("💚  สนับสนุน (Supporters)")
        act_donate.triggered.connect(self.open_supporters_dialog)

        self.tray_menu.addSeparator()
        act_exit = self.tray_menu.addAction("❌  ออกจากโปรแกรม (Exit)")
        act_exit.triggered.connect(self.quit_application)

    def open_supporters_dialog(self):
        from supporter_dialog import SupportersDialog
        dlg = SupportersDialog(self, app_name="GameVault by MeN9CH")
        exec_dialog(dlg)

    def on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.show_and_activate()

    def show_and_activate(self):
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        try:
            import ctypes
            hwnd = int(self.winId())
            ctypes.windll.user32.ShowWindow(hwnd, 9)  # 9 = SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        QtCore.QTimer.singleShot(60, lambda: self.rearrange_grid(update_tabs=False))

    def quit_application(self):
        self._force_quit = True
        if hasattr(self, '_local_server') and self._local_server:
            self._local_server.close()
            QLocalServer.removeServer("GameVault_SingleInstance_IPC")
        if hasattr(self, 'tray_icon'):
            self.tray_icon.hide()
        QApplication.quit()

    def closeEvent(self, event):
        min_to_tray = self.db.get_setting("minimize_to_tray_on_close", True)
        if not self._force_quit and min_to_tray and QSystemTrayIcon.isSystemTrayAvailable():
            event.ignore()
            self.hide()
            # Notify user on first minimize
            if not self.db.get_setting("tray_balloon_shown", False):
                self.tray_icon.showMessage(
                    "GameVault - Game & Software Library by MeN9CH",
                    "GameVault ยังคงทำงานอยู่ใน System Tray\nคลิกขวาที่ไอคอนเพื่อเลือก 5 รายการล่าสุด หรือเปิดคลังได้ตลอดเวลาครับ",
                    QSystemTrayIcon.MessageIcon.Information,
                    3000
                )
                self.db.set_setting("tray_balloon_shown", True)
        else:
            event.accept()


def main():
    try:
        import ctypes
        myappid = 'gamevault.launcher.app.1.0'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("GameVault")
    app.setQuitOnLastWindowClosed(False)

    # Single-Instance Check via Named Pipe / QLocalSocket
    SINGLE_INSTANCE_KEY = "GameVault_SingleInstance_IPC"
    ipc_socket = QLocalSocket()
    ipc_socket.connectToServer(SINGLE_INSTANCE_KEY)
    if ipc_socket.waitForConnected(400):
        # Instance already running! Send show signal and exit immediately
        start_minimized = "--minimized" in sys.argv or "--tray" in sys.argv
        if not start_minimized:
            ipc_socket.write(b"SHOW\n")
            ipc_socket.waitForBytesWritten(1000)
        ipc_socket.disconnectFromServer()
        sys.exit(0)

    # Load and register Noto Sans Thai application font
    font_path = get_asset_path(os.path.join("assets", "fonts", "NotoSansThai.ttf"))
    if os.path.exists(font_path):
        font_id = QFontDatabase.addApplicationFont(font_path)
        if font_id >= 0:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                app.setFont(QFont(families[0], 10))
            else:
                app.setFont(QFont("Noto Sans Thai", 10))
        else:
            app.setFont(QFont("Noto Sans Thai", 10))
    else:
        app.setFont(QFont("Noto Sans Thai", 10))

    icon_path = get_asset_path("icon.png")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    # Enable autostart by default if not set
    base_dir = get_app_dir()
    db_path = str(base_dir / "games.json")
    covers_dir = str(base_dir / "covers")
    tmp_db = LibraryDB(db_path=db_path, covers_dir=covers_dir)
    if tmp_db.get_setting("run_on_startup", None) is None:
        set_windows_autostart(True)
        tmp_db.set_setting("run_on_startup", True)

    window = MainWindow()

    # Start IPC server to accept wake-up signals from secondary instances
    local_server = QLocalServer()
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    if local_server.listen(SINGLE_INSTANCE_KEY):
        def handle_new_ipc_connection():
            client_conn = local_server.nextPendingConnection()
            if client_conn:
                def on_ready_read():
                    try:
                        data = bytes(client_conn.readAll()).decode("utf-8", errors="ignore")
                        if "SHOW" in data:
                            window.show_and_activate()
                    finally:
                        client_conn.disconnectFromServer()
                client_conn.readyRead.connect(on_ready_read)
        local_server.newConnection.connect(handle_new_ipc_connection)
        window._local_server = local_server

    start_minimized = "--minimized" in sys.argv or "--tray" in sys.argv
    if not start_minimized:
        window.show()
    else:
        # Started straight into the tray (Windows autostart): trim after startup work settles
        QtCore.QTimer.singleShot(8000, window._trim_memory_if_hidden)

    sys.exit(app.exec())


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()

    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    main()
