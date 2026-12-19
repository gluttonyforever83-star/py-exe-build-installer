import PyInstaller.__main__
PyInstaller.__main__.run(["--noconfirm","--onefile","--noconsole","--name","build_installer","--runtime-hook","_rt_hook.py","--collect-all","customtkinter","build_installer.py"])
