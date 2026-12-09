import re
from pathlib import Path
from transcriber import core
import transcriber

ROOT = Path(__file__).resolve().parents[1]
ISS = (ROOT / "installer" / "TranscriptStudio.iss").read_text(encoding="utf-8")
PS1 = (ROOT / "build_windows.ps1").read_text(encoding="utf-8")


def setting(k):
    m = re.search(rf"^[ \t]*{k}[ \t]*=[ \t]*(.*)$", ISS, re.M | re.I)
    return m and m.group(1).strip()


def test_iss_per_user_no_admin():
    assert setting("PrivilegesRequired") == "lowest"
    assert setting("DefaultDirName") == r"{localappdata}\Programs\TranscriptStudio"
    assert not setting("PrivilegesRequiredOverridesAllowed")   # no "dialog"/"commandline" elevation
    assert not re.search(r"PrivilegesRequired\s*=\s*admin", ISS, re.I)
    assert not re.search(r"\{(commonpf|pf|commondesktop|commonprograms)", ISS)   # only per-user locations
    assert "RegWrite" not in ISS   # HKLM is only read (WebView2 check)


def test_iss_stable_appid_and_single_version_source():
    assert setting("AppId") == "{{E55BCAD9-49A5-49E1-AC46-A9E814D5F9A8}"
    assert setting("AppVersion") == "{#AppVersion}" and "#error" in ISS
    assert re.fullmatch(r"\d+\.\d+\.\d+", transcriber.__version__)
    assert "transcriber.__version__" in PS1 and "/DAppVersion=$ver" in PS1


def test_iss_uninstall_asks_and_defaults_to_keep():
    m = re.search(r"usPostUninstall.*?SuppressibleMsgBox\((.*?)\)\s*=\s*IDYES.*?DelTree", ISS, re.S)
    assert m and "MB_DEFBUTTON2" in m.group(1) and m.group(1).rstrip().endswith("IDNO")
    assert "{localappdata}\\TranscriptStudio'" in ISS


def test_iss_shortcuts_webview2_output():
    assert "{autoprograms}" in ISS and re.search(r'\{autodesktop\}.*Tasks: desktopicon', ISS)
    assert re.search(r'Name: "desktopicon".*Flags: unchecked', ISS)
    assert "F3017226-FE2A-4295-8BDF-00C3A9A7E4C5" in ISS and "MicrosoftEdgeWebview2Setup.exe" in ISS
    assert "https://developer.microsoft.com/microsoft-edge/webview2/" in ISS
    assert setting("OutputBaseFilename") == "TranscriptStudio-Setup" and setting("OutputDir") == r"..\dist"
    assert r'Source: "..\dist\TranscriptStudio\*"' in ISS


def test_build_script_uses_iscc_and_prints_sha256():
    assert "ISCC.exe" in PS1 and "installer\\TranscriptStudio.iss" in PS1
    assert "winget install --id JRSoftware.InnoSetup" in PS1
    assert "Get-FileHash -Algorithm SHA256" in PS1


def test_main_has_no_bin_path():
    src = (ROOT / "transcriber" / "main.py").read_text()
    assert '"bin"' not in src and "PATH" not in src


def test_migrate_legacy_models(tmp_path):
    old = tmp_path / "models" / "models--Systran--faster-whisper-small"
    old.mkdir(parents=True); (old / "model.bin").write_bytes(b"m")
    assert core.migrate_legacy_models(tmp_path) is True
    assert not (tmp_path / "models").exists()
    assert (tmp_path / "deps" / "hf-models" / "models--Systran--faster-whisper-small" / "model.bin").read_bytes() == b"m"
    assert core.migrate_legacy_models(tmp_path) is False   # idempotent


def test_migrate_never_overwrites(tmp_path):
    (tmp_path / "models").mkdir(); (tmp_path / "models" / "a").write_text("old")
    (tmp_path / "deps" / "hf-models").mkdir(parents=True); (tmp_path / "deps" / "hf-models" / "b").write_text("new")
    assert core.migrate_legacy_models(tmp_path) is False
    assert (tmp_path / "models" / "a").read_text() == "old" and (tmp_path / "deps" / "hf-models" / "b").read_text() == "new"


def test_migrate_noop_without_old(tmp_path):
    assert core.migrate_legacy_models(tmp_path) is False and not (tmp_path / "deps").exists()


def test_model_dir_under_deps(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIBER_HOME", str(tmp_path))
    assert core.model_dir() == tmp_path / "deps" / "hf-models"


def test_winget_only_with_install_tools_switch():
    lines = PS1.splitlines()
    assert re.match(r"^\s*param\(\[switch\]\$InstallTools\)", next(l for l in lines if l.strip() and not l.lstrip().startswith("#")))
    gate = PS1.index("if (-not $InstallTools)")
    block = PS1[gate:PS1.index("}", gate)]
    assert "exit 1" in block and "winget install --id JRSoftware.InnoSetup" in block and "-InstallTools" in block
    # every actual winget invocation (not messages) must come right after an -InstallTools refusal gate
    gates = [m.end() for m in re.finditer(r"if \((-not |!)\$InstallTools\) \{[^}]*\}", PS1)]
    runs = [m.start() for m in re.finditer(r"^\s*winget install", PS1, re.M)]
    assert runs and all(any(g < r and not any(g < o < r for o in runs) for g in gates) for r in runs)
    assert any(r > gate + len(block) and "JRSoftware.InnoSetup" in PS1[r:PS1.index("\n", r)] for r in runs)
