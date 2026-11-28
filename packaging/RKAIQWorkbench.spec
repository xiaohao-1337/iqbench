from pathlib import Path


ROOT = Path(SPECPATH).parent
datas = [(str(ROOT / "rkaiq_desktop/assets/guide"), "rkaiq_desktop/assets/guide")]
datas.extend((str(script), "board") for script in (ROOT / "board").glob("*.py"))

a = Analysis([str(ROOT / "launch.py")], pathex=[str(ROOT)], datas=datas, excludes=["tkinter"])
# The Widgets app uses the Windows raster backend; leave ICU resolution to Windows.
unused = {"opengl32sw.dll", "qdirect2d.dll", "qminimal.dll", "qoffscreen.dll"}
binaries = [entry for entry in a.binaries if (name := Path(entry[0]).name.lower()) not in unused
            and not name.startswith(("icuuc.", "icuin.", "icudt"))]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RKAIQWorkbench",
          console=False, icon="NONE", upx=False)
coll = COLLECT(exe, binaries, a.datas, name="RKAIQWorkbench", upx=False)
