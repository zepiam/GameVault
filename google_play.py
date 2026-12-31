"""
google_play.py - Google Play Games (PC) support.

Play Games has no per-game .exe. Each installed game gets a shortcut whose target is a URI:
    googleplaygames://launch/?id=<android package>&lid=..&pid=..
Opening that URI starts the game itself, without going through the Play Games library page.

GameVault stores the URI as the game's exe_path, so the entry keeps working even if the
original shortcut is deleted.
"""

import glob
import os
import re
import winreg
from typing import Dict, List, Optional

SCHEME = "googleplaygames://"
_URL_CHARS = rb"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]"
_URI_ASCII = re.compile(rb"googleplaygames://" + _URL_CHARS + rb"+", re.I)
_URI_UTF16 = re.compile(
    b"".join(re.escape(bytes([c])) + rb"\x00" for c in b"googleplaygames://")
    + rb"(?:" + _URL_CHARS + rb"\x00)+", re.I)
_LAUNCH_URI = re.compile(r"^googleplaygames://launch/?\?(?:[^#]*&)?id=([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)(?:&|$)", re.I)


def get_package(uri: Optional[str]) -> Optional[str]:
    """Android package name of a Play Games launch URI, or None if it is not one."""
    m = _LAUNCH_URI.match(uri or "")
    return m.group(1) if m else None


def is_google_play_game(game: Dict) -> bool:
    return get_package(game.get("exe_path")) is not None


def is_client_installed() -> bool:
    """True if Windows has a handler for googleplaygames:// links."""
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"googleplaygames\shell\open\command"))
        return True
    except OSError:
        return False


def read_shortcut(path: str) -> Optional[Dict]:
    """
    Returns {"name", "package", "uri", "shortcut"} for a Play Games shortcut (.lnk / .url),
    or None for any other file. The URI is read from the file's bytes because
    WScript.Shell reports an empty TargetPath for shortcuts that point to a URI.
    """
    if os.path.splitext(path)[1].lower() not in (".lnk", ".url"):
        return None
    try:
        if os.path.getsize(path) > 1024 * 1024:
            return None
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None

    found = [m.decode("ascii") for m in _URI_ASCII.findall(data)]
    found += [m.decode("utf-16-le") for m in _URI_UTF16.findall(data)]
    found = [u for u in found if get_package(u)]
    if not found:
        return None
    uri = max(found, key=len)
    return {
        "name": _shortcut_title(path),
        "package": get_package(uri),
        "uri": uri,
        "shortcut": path,
    }


def _shortcut_title(path: str) -> str:
    """The comment ("Trickcal:Chibi Go - Google Play Games") keeps characters that are not
    allowed in file names, so it is preferred over the file name."""
    stem = os.path.splitext(os.path.basename(path))[0].strip()
    if path.lower().endswith(".lnk"):
        try:
            import win32com.client
            comment = win32com.client.Dispatch("WScript.Shell").CreateShortcut(path).Description or ""
            m = re.match(r"^(.+?)\s*[-\u2013\u2014]\s*Google Play Games\s*$", comment.strip())
            # WScript.Shell turns characters outside the system code page into '?'
            if m and m.group(1).count("?") <= stem.count("?"):
                return m.group(1).strip()
        except Exception:
            pass
    return stem


def find_installed_games() -> List[Dict]:
    """Finds games through the shortcuts Play Games creates (Start Menu first, then Desktop)."""
    folders = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("ProgramData", ""), r"Microsoft\Windows\Start Menu\Programs"),
    ]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            folders.append(os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0]))
    except OSError:
        folders.append(os.path.join(os.path.expanduser("~"), "Desktop"))
    folders.append(os.path.join(os.environ.get("PUBLIC", ""), "Desktop"))

    games: Dict[str, Dict] = {}
    for folder in folders:
        if not os.path.isabs(folder):
            continue
        is_desktop = os.path.basename(folder).lower() != "programs"
        for root, dirs, files in os.walk(folder):
            if is_desktop:
                dirs.clear()  # top level only; a Desktop can hold huge folders
            for fn in files:
                info = read_shortcut(os.path.join(root, fn))
                if info:
                    games.setdefault(info["package"], info)
    return sorted(games.values(), key=lambda g: g["name"].lower())


def _image_cache_dirs() -> List[str]:
    roots = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"Software\Google\Play Games", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            roots.append(winreg.QueryValueEx(k, "CustomInstallLocationUserAppDataFolder")[0])
    except OSError:
        pass
    roots.append(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Play Games"))
    result = []
    for r in roots:
        if r:
            esc = glob.escape(r)
            result += glob.glob(os.path.join(esc, "image_cache")) + glob.glob(os.path.join(esc, "*", "image_cache"))
    return result


def create_cover(package: str, dest_path: str) -> bool:
    """Builds a 600x900 cover from the icon and artwork Play Games already cached locally."""
    icon_path = background_path = None
    for d in _image_cache_dirs():
        for ext in ("png", "ico"):
            p = os.path.join(d, f"{package}.appicon.{ext}")
            if not icon_path and os.path.isfile(p):
                icon_path = p
        p = os.path.join(d, f"{package}.background.png")
        if not background_path and os.path.isfile(p):
            background_path = p
    if not icon_path:
        return False

    try:
        from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps
        size = (600, 900)
        with Image.open(icon_path) as im:
            icon = im.convert("RGBA")
        if background_path:
            with Image.open(background_path) as im:
                art = im.convert("RGB")
        else:
            art = Image.new("RGB", icon.size, "#0f172a")
            art.paste(icon, mask=icon.getchannel("A"))

        cover = ImageOps.fit(art, size, method=Image.Resampling.LANCZOS)
        cover = ImageEnhance.Brightness(cover.filter(ImageFilter.GaussianBlur(22))).enhance(0.6)

        side = 400
        icon = ImageOps.fit(icon, (side, side), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (side * 2, side * 2), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, side * 2 - 1, side * 2 - 1), radius=150, fill=255)
        mask = mask.resize((side, side), Image.Resampling.LANCZOS)
        layer = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        layer.paste(icon, mask=mask)
        cover.paste(layer, ((size[0] - side) // 2, (size[1] - side) // 2), layer)

        os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
        cover.save(dest_path, "JPEG", quality=95)
        return True
    except Exception as e:
        print(f"[GooglePlay] Cover for {package} failed: {e}")
        return False


def _same_package(path: str, package: str) -> bool:
    # ignored_paths holds normalized, lower-cased paths ("googleplaygames:\\launch\\?id=...")
    p = path.lower()
    return p.startswith("googleplaygames:") and re.search(rf"[?&]id={re.escape(package.lower())}(&|$)", p) is not None


def add_to_library(db, info: Dict) -> Optional[Dict]:
    """Adds a game found by read_shortcut(). Returns None if it is already in the library."""
    for g in db.get_all_games():
        if get_package(g.get("exe_path")) == info["package"]:
            return None
    # Explicitly adding a game again undoes an earlier "Remove from Library"
    ignored = db.get_setting("ignored_paths", [])
    kept = [p for p in ignored if not _same_package(p, info["package"])]
    if len(kept) != len(ignored):
        db.set_setting("ignored_paths", kept)
    # folder_path stays empty: the shortcut's folder (Desktop / Start Menu) is not the game's folder
    game = db.add_game(name=info["name"], exe_path=info["uri"], folder_path="", source="googleplay")
    create_cover(info["package"], game["cover_path"])
    return game


_last_auto_listing: Optional[List] = None


def auto_add_new_games(db) -> List[Dict]:
    """
    Adds newly installed games without user action; cheap enough to call on a timer.
    Only looks at the Start Menu folder Play Games maintains, and does nothing while that
    folder is unchanged. Games the user removed from the library are not added back.
    """
    global _last_auto_listing
    listing = []
    for base in (os.environ.get("APPDATA", ""), os.environ.get("ProgramData", "")):
        folder = os.path.join(base, r"Microsoft\Windows\Start Menu\Programs\Google Play Games")
        try:
            with os.scandir(folder) as it:
                listing += [(e.path, e.stat().st_mtime) for e in it if e.is_file()]
        except OSError:
            pass
    listing.sort()
    if listing == _last_auto_listing:
        return []
    _last_auto_listing = listing

    ignored = db.get_setting("ignored_paths", [])
    added = []
    for path, _ in listing:
        info = read_shortcut(path)
        if not info or any(_same_package(p, info["package"]) for p in ignored):
            continue
        game = add_to_library(db, info)
        if game:
            added.append(game)
    return added
