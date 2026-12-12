"""
game_files.py - Safe deletion of a local game's install folder from disk.

All safety decisions live here (no UI), so they can be tested on their own:
  - resolve_game_folder(): which folder would be deleted, or why it is refused
  - folder_stats():        total size / file count for the confirmation dialog
  - delete_folder():       move to Recycle Bin or delete permanently
"""

import os
import shutil
import stat
from typing import Dict, Iterable, List, Optional, Tuple


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def _is_inside(child: str, parent: str) -> bool:
    """True if child == parent or child is somewhere below parent (both normalized)."""
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:  # different drives
        return False


def _protected_folders() -> List[str]:
    """Folders that must never be deleted, nor any folder that contains them."""
    env = os.environ
    home = os.path.expanduser("~")
    candidates = [
        env.get("SystemRoot", r"C:\Windows"),
        env.get("ProgramFiles", r"C:\Program Files"),
        env.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        env.get("ProgramData", r"C:\ProgramData"),
        env.get("PUBLIC", r"C:\Users\Public"),
        os.path.dirname(home),  # C:\Users
        home,
        os.path.join(home, "Desktop"),
        os.path.join(home, "Documents"),
        os.path.join(home, "Downloads"),
        os.path.join(home, "AppData"),
        os.path.join(home, "OneDrive"),
    ]
    return [_norm(c) for c in candidates if c]


def resolve_game_folder(
    game: Dict,
    all_games: Iterable[Dict],
    monitored_folders: Iterable[str],
    app_dir: str,
) -> Tuple[Optional[str], str]:
    """
    Works out which folder deleting this game would remove.
    Returns (folder, "") when deletion is allowed, or (None, reason) when it is refused.

    The game's root folder is folder_path (or the exe's folder). If that folder sits deeper
    inside a monitored folder (e.g. G:\\Games\\X\\game), the direct child of the monitored
    folder (G:\\Games\\X) is used instead, as long as no other library item lives there.
    """
    if game.get("is_software") or game.get("item_type") == "software":
        return None, "ฟังก์ชันนี้ใช้ได้กับเกมเท่านั้น ไม่รองรับโปรแกรม (Software)"

    exe = game.get("exe_path") or ""
    folder = game.get("folder_path") or (os.path.dirname(exe) if exe else "")
    if not folder or not os.path.isdir(folder):
        return None, "ไม่พบโฟลเดอร์ของเกมนี้ในเครื่อง (อาจถูกลบหรือย้ายไปแล้ว)"
    folder_display = os.path.normpath(os.path.abspath(folder))  # original letter case, for the UI
    folder = _norm(folder)  # case-folded, for comparisons

    # The executable must live inside the folder we are about to delete
    if exe and os.path.splitext(exe)[1].lower() in (".exe", ".bat", ".cmd"):
        if not _is_inside(_norm(exe), folder):
            return None, "ไฟล์เกมไม่ได้อยู่ในโฟลเดอร์นี้ จึงไม่ปลอดภัยที่จะลบทั้งโฟลเดอร์"

    others = [g for g in all_games if g.get("id") != game.get("id")]
    other_paths = []
    for g in others:
        for key in ("exe_path", "folder_path", "lnk_path"):
            p = g.get(key)
            if p:
                other_paths.append(_norm(p))

    def contains_other_items(root: str) -> bool:
        return any(_is_inside(p, root) for p in other_paths)

    # Promote a deep folder to the game's top folder directly under a monitored folder
    root = folder
    # Deepest monitored folder first (H:\ and H:\SteamLibrary\... can both be monitored)
    for m_norm in sorted((_norm(m) for m in (monitored_folders or []) if m), key=len, reverse=True):
        if _is_inside(folder, m_norm) and folder != m_norm:
            rel = os.path.relpath(folder, m_norm)
            top = _norm(os.path.join(m_norm, rel.split(os.sep)[0]))
            if top != folder and not contains_other_items(top):
                root = top
            break

    # --- Hard safety guards ---
    if os.path.dirname(root) == root:
        return None, f"ไม่อนุญาตให้ลบทั้งไดรฟ์ ({root})"
    for prot in _protected_folders():
        if _is_inside(prot, root):
            return None, f"โฟลเดอร์นี้เป็นหรือครอบโฟลเดอร์ระบบสำคัญ ({prot}) จึงลบไม่ได้"
    if app_dir:
        app_norm = _norm(app_dir)
        if _is_inside(app_norm, root) or _is_inside(root, app_norm):
            return None, "โฟลเดอร์นี้เป็นส่วนหนึ่งของ GameVault เอง จึงลบไม่ได้"
    for m in monitored_folders or []:
        if m and _is_inside(_norm(m), root) and _norm(m) != root:
            return None, f"โฟลเดอร์นี้ครอบโฟลเดอร์ที่ GameVault ใช้สแกนเกม ({m}) จึงลบไม่ได้"
    if contains_other_items(root):
        names = [g.get("name", "?") for g in others
                 if any(g.get(k) and _is_inside(_norm(g[k]), root) for k in ("exe_path", "folder_path", "lnk_path"))]
        listed = ", ".join(names[:3]) + (" ..." if len(names) > 3 else "")
        return None, f"ในโฟลเดอร์นี้มีเกม/โปรแกรมอื่นในคลังอยู่ด้วย ({listed}) จึงไม่ลบเพื่อความปลอดภัย"

    # Return the path with its original letter case (root is always folder or one of its parents)
    display = folder_display
    for _ in range(folder.count(os.sep) - root.count(os.sep)):
        display = os.path.dirname(display)
    return display, ""


def folder_stats(path: str) -> Tuple[int, int]:
    """Returns (total_bytes, file_count) of a folder, skipping anything unreadable."""
    total = 0
    count = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                            count += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return total, count


def format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def delete_folder(path: str, permanent: bool) -> Tuple[bool, str]:
    """
    Deletes the folder. permanent=False moves it to the Windows Recycle Bin.
    Returns (success, error_message). On partial failure the folder may still exist.
    """
    if not os.path.isdir(path):
        return False, "ไม่พบโฟลเดอร์แล้ว"

    if not permanent:
        try:
            from PyQt6.QtCore import QFile
            ok, _ = QFile.moveToTrash(path)
        except Exception as e:
            return False, f"ย้ายไปถังขยะไม่สำเร็จ: {e}"
        if ok and not os.path.exists(path):
            return True, ""
        return False, ("ย้ายไปถังขยะไม่สำเร็จ อาจมีไฟล์ถูกเปิดใช้งานอยู่ (เช่น เกมยังเปิดอยู่) "
                       "หรือโฟลเดอร์ใหญ่เกินขนาดถังขยะ")

    errors: List[str] = []

    def on_error(func, p, exc_info):
        # Clear read-only flag (common in game folders) and retry once
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception as e:
            errors.append(f"{p}: {e}")

    shutil.rmtree(path, onerror=on_error)
    if os.path.exists(path):
        detail = errors[0] if errors else ""
        return False, ("ลบได้ไม่ครบ อาจมีไฟล์ถูกเปิดใช้งานอยู่ (เช่น เกมยังเปิดอยู่)"
                       + (f"\n{detail}" if detail else ""))
    return True, ""
