#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Сборщик установщика для AI Assistant (Windows).

app.py  ->  EXE (PyInstaller)  ->  Setup.exe с мастером установки (Inno Setup)

Запуск:  двойной клик по build_installer.bat   (или: python build_installer.py)
Без окна: python build_installer.py --cli
"""

import glob
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG_PATH = HERE / "build_config.json"
WORK = HERE / "build_work"
OUT = HERE / "output"
DATA_FOLDER = "AIAssistant"  # папка данных в %LOCALAPPDATA%, должна совпадать с app.py
NOWIN = 0x08000000 if os.name == "nt" else 0

DEFAULTS = {
    "name": "AI Assistant",
    "exe": "AIAssistant",
    "version": "1.0.0",
    "publisher": "AI Assistant",
    "source": "app.py",
    "portable": False,
    "app_id": "",
}

DISCLAIMER = (
    "ВНИМАНИЕ! Вы должны подтвердить согласие на то, чтобы ИИ управлял вашим ПК и файлами, "
    "но вы соглашаетесь на то, что ни разработчик, ни искусственный интеллект не будет отвечать "
    "за потерю файлов или риск окирпичить ваш телефон при прошивке "
    "(также не советуется прошивать основной телефон).\r\n\r\n"
    "Программа запускает команды adb/fastboot и может скачивать официальные platform-tools с dl.google.com. "
    "Настройки (включая API-ключ) хранятся локально в папке %LOCALAPPDATA%\\" + DATA_FOLDER + "."
)

ISS = r'''
[Setup]
AppId={{@@GUID@@}
AppName=@@NAME@@
AppVersion=@@VERSION@@
AppVerName=@@NAME@@ @@VERSION@@
AppPublisher=@@PUBLISHER@@
DefaultDirName={autopf}\@@NAME@@
DefaultGroupName=@@NAME@@
DisableProgramGroupPage=yes
OutputDir=@@OUT@@
OutputBaseFilename=@@EXE@@-Setup
SetupIconFile=@@ICON@@
UninstallDisplayIcon={app}\@@EXE@@.exe
UninstallDisplayName=@@NAME@@
WizardStyle=modern
WizardImageFile=@@WIZ1@@,@@WIZ2@@
WizardSmallImageFile=@@SMALL1@@,@@SMALL2@@
Compression=lzma2/max
SolidCompression=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
InfoBeforeFile=@@DISCLAIMER@@
VersionInfoVersion=@@VER4@@
VersionInfoCompany=@@PUBLISHER@@
VersionInfoDescription=@@NAME@@ Setup
ShowLanguageDialog=auto
CloseApplications=yes
@@ARCH@@

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "@@DIST@@\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\@@NAME@@"; Filename: "{app}\@@EXE@@.exe"
Name: "{autodesktop}\@@NAME@@"; Filename: "{app}\@@EXE@@.exe"; Tasks: desktopicon

[Run]
Name: "{app}\@@EXE@@.exe"; Description: "{cm:LaunchProgram,@@NAME@@}"; Flags: nowait postinstall skipifsilent

[CustomMessages]
russian.DelData=Удалить также настройки, API-ключ и скачанные platform-tools?
english.DelData=Also delete settings, API key and downloaded platform-tools?

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    if MsgBox(ExpandConstant('{cm:DelData}'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(ExpandConstant('{localappdata}\@@DATA@@'), True, True, True);
end;
'''


# ───────────────────────────── конфиг ─────────────────────────────
def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CFG_PATH.read_text("utf-8")))
    except Exception:
        pass
    if not cfg.get("app_id"):
        cfg["app_id"] = str(uuid.uuid4()).upper()  # постоянный AppId — обновления ставятся поверх
    return cfg


def save_cfg(cfg):
    CFG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), "utf-8")


# ───────────────────────────── графика ─────────────────────────────
def _pil():
    try:
        from PIL import Image, ImageDraw
        return Image, ImageDraw
    except ImportError:
        raise RuntimeError("Не установлен Pillow. Выполните: pip install pillow")


def logo(size):
    Image, ImageDraw = _pil()
    S = size * 4
    grad = Image.new("RGBA", (S, S))
    g = ImageDraw.Draw(grad)
    for y in range(S):
        t = y / (S - 1)
        g.line([(0, y), (S, y)], fill=(int(124 + (79 - 124) * t), int(140 + (91 - 140) * t), int(255 + (213 - 255) * t), 255))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.22), fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    c, r = S // 2, int(S * 0.28)
    d.polygon([(c, c - r), (c + r, c), (c, c + r), (c - r, c)], fill=(255, 255, 255, 255))
    r2 = int(r * 0.42)
    d.polygon([(c, c - r2), (c + r2, c), (c, c + r2), (c - r2, c)], fill=(79, 91, 213, 255))
    return img.resize((size, size), Image.LANCZOS)


def wizard_image(w, h):
    Image, ImageDraw = _pil()
    S = 2
    img = Image.new("RGB", (w * S, h * S))
    d = ImageDraw.Draw(img)
    for y in range(h * S):
        t = y / (h * S - 1)
        d.line([(0, y), (w * S, y)], fill=(int(11 + 19 * t), int(13 + 23 * t), int(18 + 60 * t)))
    lg = logo(int(w * S * 0.55))
    img.paste(lg, ((w * S - lg.width) // 2, int(h * S * 0.14)), lg)
    y0 = int(h * S * 0.5)
    d.rectangle([int(w * S * 0.2), y0, int(w * S * 0.8), y0 + S * 2], fill=(124, 140, 255))
    return img.resize((w, h), Image.LANCZOS)


def small_image(size):
    Image, _ = _pil()
    img = Image.new("RGB", (size, size), (255, 255, 255))
    lg = logo(int(size * 0.9))
    img.paste(lg, ((size - lg.width) // 2, (size - lg.height) // 2), lg)
    return img


def make_assets(dst, log):
    dst.mkdir(parents=True, exist_ok=True)
    custom = HERE / "icon.ico"
    ico = dst / "icon.ico"
    if custom.is_file():
        shutil.copy(custom, ico)
        log("Использую вашу иконку icon.ico")
    else:
        logo(256).save(ico, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    wizard_image(164, 314).save(dst / "wiz1.bmp", "BMP")
    wizard_image(328, 628).save(dst / "wiz2.bmp", "BMP")
    small_image(55).save(dst / "small1.bmp", "BMP")
    small_image(110).save(dst / "small2.bmp", "BMP")
    (dst / "disclaimer.txt").write_text(DISCLAIMER, "utf-8-sig")
    return ico


# ───────────────────────────── файлы сборки ─────────────────────────────
def ver4(version):
    p = [int(x) for x in version.split(".")] + [0] * 4
    return p[:4]


def make_version_file(path, cfg):
    v = ver4(cfg["version"])
    vs = ".".join(str(x) for x in v)
    tup = "(%d, %d, %d, %d)" % tuple(v)
    txt = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={tup}, prodvers={tup}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', {cfg['publisher']!r}),
      StringStruct('FileDescription', {cfg['name']!r}),
      StringStruct('FileVersion', {vs!r}),
      StringStruct('InternalName', {cfg['exe']!r}),
      StringStruct('OriginalFilename', {cfg['exe'] + '.exe'!r}),
      StringStruct('ProductName', {cfg['name']!r}),
      StringStruct('ProductVersion', {vs!r}),
      StringStruct('LegalCopyright', {cfg['publisher']!r})])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    Path(path).write_text(txt, "utf-8")


def make_iss(path, cfg, assets, dist_dir):
    arch = ""
    if struct.calcsize("P") * 8 == 64:
        arch = "ArchitecturesAllowed=x64compatible\nArchitecturesInstallIn64BitMode=x64compatible"
    rep = {
        "GUID": cfg["app_id"], "NAME": cfg["name"], "VERSION": cfg["version"], "PUBLISHER": cfg["publisher"],
        "EXE": cfg["exe"], "OUT": str(OUT), "ICON": str(assets / "icon.ico"),
        "WIZ1": str(assets / "wiz1.bmp"), "WIZ2": str(assets / "wiz2.bmp"),
        "SMALL1": str(assets / "small1.bmp"), "SMALL2": str(assets / "small2.bmp"),
        "DISCLAIMER": str(assets / "disclaimer.txt"), "VER4": ".".join(map(str, ver4(cfg["version"]))),
        "ARCH": arch, "DIST": str(dist_dir), "DATA": DATA_FOLDER,
    }
    txt = ISS
    for k, v in rep.items():
        txt = txt.replace("@@%s@@" % k, v)
    Path(path).write_text(txt, "utf-8-sig")


def decode(b):
    for enc in ("utf-8", "cp866"):
        try:
            return b.decode(enc)
        except Exception:
            pass
    return b.decode("utf-8", "replace")


def run(cmd, log, cwd=None):
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         creationflags=NOWIN)
    for raw in iter(p.stdout.readline, b""):
        line = decode(raw).rstrip()
        if line:
            log(line)
    return p.wait()


def find_iscc():
    w = shutil.which("ISCC")
    if w:
        return w
    bases = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
             os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")]
    for b in bases:
        if not b:
            continue
        for d in sorted(glob.glob(os.path.join(b, "Inno Setup *")), reverse=True):
            c = os.path.join(d, "ISCC.exe")
            if os.path.isfile(c):
                return c
    return None


def ensure_inno(log):
    p = find_iscc()
    if p:
        return p
    log("Inno Setup не найден — скачиваю официальный установщик с jrsoftware.org…")
    tmp = Path(tempfile.mkdtemp(prefix="inno_")) / "is.exe"
    req = urllib.request.Request("https://jrsoftware.org/download.php/is.exe", headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
    except Exception as e:
        raise RuntimeError("Не удалось скачать Inno Setup (%s). Установите его вручную с https://jrsoftware.org/isdl.php "
                           "и запустите сборку снова." % e)
    if tmp.stat().st_size < 1_000_000:
        raise RuntimeError("Скачан неполный файл Inno Setup. Проверьте интернет и повторите.")
    log("Устанавливаю Inno Setup (тихо, только для вашего пользователя)…")
    run([str(tmp), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/CURRENTUSER"], log)
    p = find_iscc()
    if not p:
        raise RuntimeError("Inno Setup не установился. Поставьте его вручную: https://jrsoftware.org/isdl.php")
    return p


def validate(cfg):
    if not cfg["name"].strip() or re.search(r'[\\/:*?"<>|]', cfg["name"]):
        raise ValueError("Название пустое или содержит недопустимые символы \\ / : * ? \" < > |")
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", cfg["exe"]):
        raise ValueError("Имя EXE: только латиница, цифры, _ и -")
    if not re.fullmatch(r"\d+(\.\d+){0,3}", cfg["version"]):
        raise ValueError("Версия должна быть вида 1.0.0")
    if not cfg["publisher"].strip():
        raise ValueError("Укажите издателя")
    src = Path(cfg["source"])
    if not src.is_absolute():
        src = HERE / src
    if not src.is_file():
        raise ValueError("Не найден исходный файл: %s" % src)
    return src


# ───────────────────────────── сборка ─────────────────────────────
def build(cfg, log, step=lambda n, total, text: None):
    if sys.platform != "win32":
        raise RuntimeError("Сборка установщика работает только в Windows.")
    src = validate(cfg)
    total = 5 if cfg.get("portable") else 4
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    OUT.mkdir(exist_ok=True)
    n = 0

    n += 1; step(n, total, "Иконка и оформление установщика")
    assets = make_assets(WORK / "assets", log).parent
    vfile = WORK / "version.txt"
    make_version_file(vfile, cfg)

    if run([sys.executable, "-m", "PyInstaller", "--version"], lambda s: None) != 0:
        log("Устанавливаю PyInstaller…")
        if run([sys.executable, "-m", "pip", "install", "pyinstaller"], log) != 0:
            raise RuntimeError("Не удалось установить PyInstaller.")

    common = ["--noconfirm", "--clean", "--windowed", "--icon", str(assets / "icon.ico"), "--version-file", str(vfile),
              "--collect-all", "customtkinter", "--collect-data", "certifi", "--collect-submodules", "openai"]

    n += 1; step(n, total, "Сборка программы (PyInstaller) — это занимает 1–3 минуты")
    dist = WORK / "dist"
    cmd = [sys.executable, "-m", "PyInstaller", *common, "--name", cfg["exe"], "--distpath", str(dist),
           "--workpath", str(WORK / "pyi"), "--specpath", str(WORK), str(src)]
    if run(cmd, log) != 0:
        raise RuntimeError("PyInstaller завершился с ошибкой — смотрите журнал выше.")
    app_dir = dist / cfg["exe"]
    if not (app_dir / (cfg["exe"] + ".exe")).is_file():
        raise RuntimeError("EXE не найден после сборки.")

    if cfg.get("portable"):
        n += 1; step(n, total, "Портативный EXE (один файл)")
        cmd = [sys.executable, "-m", "PyInstaller", *common, "--onefile", "--name", cfg["exe"] + "-Portable",
               "--distpath", str(OUT), "--workpath", str(WORK / "pyi1"), "--specpath", str(WORK), str(src)]
        if run(cmd, log) != 0:
            raise RuntimeError("Не удалось собрать портативный EXE.")

    n += 1; step(n, total, "Поиск Inno Setup")
    iscc = ensure_inno(log)

    n += 1; step(n, total, "Сборка установщика с мастером установки")
    iss = WORK / "installer.iss"
    make_iss(iss, cfg, assets, app_dir)
    if run([iscc, str(iss)], log) != 0:
        raise RuntimeError("Inno Setup вернул ошибку — смотрите журнал выше.")
    setup = OUT / (cfg["exe"] + "-Setup.exe")
    if not setup.is_file():
        raise RuntimeError("Установщик не найден в папке output.")
    save_cfg(cfg)
    return setup


# ───────────────────────────── интерфейс ─────────────────────────────
def gui():
    import customtkinter as ctk
    from tkinter import filedialog

    BG, PANEL, PANEL2, BORDER, ACC, ACC_D, TXT, MUTE = "#0b0d12", "#12151c", "#181c25", "#242a36", "#7c8cff", "#4f5bd5", "#e6e9f0", "#7d8596"
    ctk.set_appearance_mode("dark")
    cfg = load_cfg()
    root = ctk.CTk()
    root.title("Сборщик установщика")
    root.geometry("780x720")
    root.minsize(700, 640)
    root.configure(fg_color=BG)
    q = queue.Queue()
    entries = {}

    ctk.CTkLabel(root, text="◆ Сборщик установщика", font=ctk.CTkFont(size=22, weight="bold"), text_color=TXT,
                 anchor="w").pack(fill="x", padx=26, pady=(22, 0))
    ctk.CTkLabel(root, text="app.py → EXE → Setup.exe с мастером установки (папка, ярлыки, удаление)",
                 text_color=MUTE, anchor="w").pack(fill="x", padx=26, pady=(2, 12))

    card = ctk.CTkFrame(root, fg_color=PANEL, corner_radius=16, border_width=1, border_color=BORDER)
    card.pack(fill="x", padx=22)
    card.grid_columnconfigure(1, weight=1)

    def field(row, label, key, browse=False):
        ctk.CTkLabel(card, text=label, text_color=MUTE, anchor="w", width=150).grid(row=row, column=0, padx=(16, 6), pady=7, sticky="w")
        e = ctk.CTkEntry(card, height=34, corner_radius=9, fg_color=PANEL2, border_color=BORDER)
        e.insert(0, str(cfg.get(key, "")))
        e.grid(row=row, column=1, padx=6, pady=7, sticky="ew")
        if browse:
            def pick():
                p = filedialog.askopenfilename(filetypes=[("Python", "*.py"), ("Все файлы", "*.*")])
                if p:
                    e.delete(0, "end"); e.insert(0, p)
            ctk.CTkButton(card, text="Выбрать…", width=90, height=34, corner_radius=9, fg_color=PANEL2, hover_color=BORDER,
                          command=pick).grid(row=row, column=2, padx=(6, 16), pady=7)
        entries[key] = e

    field(0, "Название программы", "name")
    field(1, "Имя EXE (латиница)", "exe")
    field(2, "Версия", "version")
    field(3, "Издатель", "publisher")
    field(4, "Исходный файл", "source", browse=True)
    portable = ctk.CTkCheckBox(card, text="Дополнительно собрать портативный EXE (один файл, без установки)",
                               fg_color=ACC_D, hover_color=ACC)
    if cfg.get("portable"):
        portable.select()
    portable.grid(row=5, column=0, columnspan=3, padx=16, pady=(6, 14), sticky="w")

    row = ctk.CTkFrame(root, fg_color="transparent")
    row.pack(fill="x", padx=22, pady=12)
    btn = ctk.CTkButton(row, text="🔨  Собрать установщик", height=42, corner_radius=11, fg_color=ACC_D, hover_color=ACC,
                        font=ctk.CTkFont(size=14, weight="bold"))
    btn.pack(side="left", fill="x", expand=True)
    btn_open = ctk.CTkButton(row, text="📂  Открыть output", height=42, width=170, corner_radius=11, fg_color=PANEL2,
                             hover_color=BORDER, state="disabled", command=lambda: os.startfile(OUT))
    btn_open.pack(side="left", padx=(10, 0))

    status = ctk.CTkLabel(root, text="Готов к сборке", text_color=MUTE, anchor="w")
    status.pack(fill="x", padx=26)
    bar = ctk.CTkProgressBar(root, mode="determinate", height=6, progress_color=ACC)
    bar.set(0)
    bar.pack(fill="x", padx=24, pady=(4, 8))
    logbox = ctk.CTkTextbox(root, fg_color="#07090d", text_color="#c9d1d9", corner_radius=12, border_width=1,
                            border_color=BORDER, font=ctk.CTkFont(family="Consolas", size=12), wrap="word")
    logbox.pack(fill="both", expand=True, padx=22, pady=(0, 18))
    logbox.configure(state="disabled")

    def log(s):
        q.put(("log", s))

    def worker(c):
        try:
            setup = build(c, log, lambda n, t, text: q.put(("step", n, t, text)))
            q.put(("done", True, "✅ Готово: %s" % setup))
        except Exception as e:
            q.put(("done", False, "❌ %s" % e))

    def start():
        c = dict(cfg)
        for k, e in entries.items():
            c[k] = e.get().strip()
        c["portable"] = bool(portable.get())
        try:
            validate(c)
        except Exception as e:
            q.put(("log", "❌ %s" % e)); return
        btn.configure(state="disabled", text="Идёт сборка…")
        btn_open.configure(state="disabled")
        bar.set(0)
        threading.Thread(target=worker, args=(c,), daemon=True).start()

    btn.configure(command=start)

    def poll():
        try:
            while True:
                it = q.get_nowait()
                if it[0] == "log":
                    logbox.configure(state="normal"); logbox.insert("end", it[1] + "\n"); logbox.see("end")
                    logbox.configure(state="disabled")
                elif it[0] == "step":
                    status.configure(text="Шаг %d из %d: %s" % (it[1], it[2], it[3]), text_color=TXT)
                    bar.set((it[1] - 1) / it[2])
                elif it[0] == "done":
                    status.configure(text=it[2], text_color="#4ade80" if it[1] else "#f87171")
                    logbox.configure(state="normal"); logbox.insert("end", "\n" + it[2] + "\n"); logbox.see("end")
                    logbox.configure(state="disabled")
                    bar.set(1 if it[1] else 0)
                    btn.configure(state="normal", text="🔨  Собрать установщик")
                    if it[1]:
                        btn_open.configure(state="normal")
        except queue.Empty:
            pass
        root.after(80, poll)

    poll()
    root.mainloop()


def cli():
    cfg = load_cfg()
    setup = build(cfg, print, lambda n, t, text: print("\n=== Шаг %d/%d: %s ===" % (n, t, text)))
    print("\nГотово:", setup)


if __name__ == "__main__":
    try:
        if "--cli" in sys.argv:
            cli()
        else:
            gui()
    except Exception as exc:
        print("Ошибка:", exc)
        sys.exit(1)
