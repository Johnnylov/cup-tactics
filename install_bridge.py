from pathlib import Path
from tempfile import NamedTemporaryFile, gettempdir
import os
import re
import subprocess


GAME_DIRECTORY = "PUKEY_GODDESS_SHOT_TRICK"
GAME_EXE = f"{GAME_DIRECTORY}-Win64-Shipping.exe"
MOD_NAME = "CupTactics"
RESOURCE_ROOT = Path(__file__).resolve().parent
RUNTIME_FILES = ("UE4SS.dll", "UE4SS-settings.ini", "LICENSE")


def data_directory():
    base = Path(os.environ.get("LOCALAPPDATA") or gettempdir())
    return base / MOD_NAME


def find_game_binaries(folder):
    folder = Path(folder)
    for candidate in (folder, folder / "Binaries" / "Win64",
                      folder / GAME_DIRECTORY / "Binaries" / "Win64"):
        if (candidate / GAME_EXE).is_file():
            return candidate.resolve()
    return None


def steam_installations():
    import winreg

    roots = set()
    for hive, name, value in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
    ):
        try:
            with winreg.OpenKey(hive, name) as key:
                roots.add(Path(winreg.QueryValueEx(key, value)[0]))
        except OSError:
            continue

    libraries = set(roots)
    for root in roots:
        try:
            registry = (root / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        for path in re.findall(r'^\s*"path"\s*"([^"]+)"', registry, re.MULTILINE):
            libraries.add(Path(path.replace("\\\\", "\\")))
    games = (find_game_binaries(library / "steamapps" / "common" / GAME_DIRECTORY) for library in libraries)
    return sorted({game for game in games if game is not None})


def game_running():
    result = subprocess.run(
        ["tasklist.exe", "/FI", f"IMAGENAME eq {GAME_EXE}", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, errors="replace", check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return GAME_EXE.casefold() in result.stdout.casefold()


def lua_path(path):
    value = path.as_posix()
    fence = ""
    while f"]{fence}]" in value:
        fence += "="
    return f"[{fence}[{value}]{fence}]"


def write_atomic(destination, data):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=destination.parent, prefix=".cup-tactics-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def install_bridge(folder, *, assets=RESOURCE_ROOT, state_dir=None):
    game = find_game_binaries(folder)
    if game is None:
        raise ValueError("没有找到游戏。请选择 Steam 的游戏安装目录。")
    state_dir = (state_dir or data_directory()).resolve()
    runtime = game / "ue4ss"
    proxy = game / "dwmapi.dll"
    library = runtime / "UE4SS.dll"
    stock = assets / "vendor" / "ue4ss"
    if (game / "UE4SS.dll").exists() and not library.is_file():
        raise ValueError("检测到旧布局的 UE4SS。请按 UE4SS 文档升级到 4.x 后再安装桥接。")
    if proxy.is_file() and not library.is_file():
        raise ValueError("游戏目录已有 dwmapi.dll，但没有识别到 UE4SS 4.x。请先确认这个文件属于哪个工具。")
    required = []
    if not library.is_file():
        required += [(stock / "ue4ss" / name, runtime / name) for name in RUNTIME_FILES
                     if not (runtime / name).exists()]
    if not proxy.is_file():
        required.append((stock / proxy.name, proxy))
    if any(not source.is_file() for source, _ in required):
        raise ValueError("当前文件夹缺少安装所需的 UE4SS 文件。请使用完整 Windows 包，或预先安装 UE4SS 4.x。")

    scripts = runtime / "Mods" / MOD_NAME / "Scripts"
    loader = (assets / "bridge" / "main.lua.in").read_text(encoding="utf-8")
    loader = loader.replace("@STATE_DIR@", lua_path(state_dir)).replace("@READER@", lua_path(scripts / "reader.lua"))
    reader = (assets / "bridge" / "reader.lua").read_bytes()
    mods = runtime / "Mods" / "mods.txt"
    existing = mods.read_bytes() if mods.is_file() else b""
    entry = re.compile(rb"(?im)^([ \t]*CupTactics[ \t]*:[ \t]*)[01]\b")
    enabled = entry.sub(lambda match: match[1] + b"1", existing)
    legacy = runtime / "Mods" / "PukeyAdvisor" / "Scripts" / "main.lua"
    if legacy.is_file() and b"[PukeyAdvisor]" in legacy.read_bytes():
        previous = re.compile(rb"(?im)^([ \t]*PukeyAdvisor[ \t]*:[ \t]*)1\b")
        enabled = previous.sub(lambda match: match[1] + b"0", enabled)
    if not entry.search(existing):
        if enabled and not enabled.endswith(b"\n"):
            enabled += b"\r\n"
        enabled += b"CupTactics : 1\r\n"

    state_dir.mkdir(parents=True, exist_ok=True)
    for source, destination in required:
        if destination != proxy:
            write_atomic(destination, source.read_bytes())
    write_atomic(scripts / "reader.lua", reader)
    write_atomic(scripts / "main.lua", loader.encode("utf-8"))
    if existing != enabled:
        write_atomic(mods, enabled)
    if not proxy.is_file():
        write_atomic(proxy, (stock / proxy.name).read_bytes())
    return game


def run_setup(selected):
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.withdraw()
    try:
        if game_running():
            messagebox.showinfo("安装桥接", "请先关闭游戏，再重新运行安装桥接。", parent=root)
            return
        if not selected:
            games = steam_installations()
            if len(games) == 1:
                selected = games[0]
            else:
                selected = filedialog.askdirectory(title="选择 Steam 游戏安装目录", parent=root)
        if selected:
            game = install_bridge(selected)
            messagebox.showinfo("桥接安装完成", f"安装位置\n{game}\n\n从 Steam 启动游戏进入酒桌，然后打开助手。", parent=root)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        messagebox.showerror("桥接安装失败", str(error), parent=root)
    finally:
        root.destroy()
