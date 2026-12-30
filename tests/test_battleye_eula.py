import importlib.util
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "accept_battleye_eula.py"
spec = importlib.util.spec_from_file_location("accept_battleye_eula", TOOL)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_eula_acceptance_idempotent_and_preserves_keys(tmp_path):
    pfx = tmp_path / "pfx"
    game = tmp_path / "DayZ"
    (pfx / "drive_c" / "users" / "steamuser").mkdir(parents=True)
    (game / "BattlEye" / "EULA").mkdir(parents=True)
    (game / "BattlEye" / "EULA" / "en.txt").write_text("TEST EULA TEXT", encoding="utf-8")
    ini = game / "BattlEye" / "BELauncher.ini"
    ini.write_text("[Launcher]\nGameID=dayz\nPrivacyBox=0\nCustomKey=keepme\n", encoding="utf-8")

    be_dir = pfx / "drive_c" / "users" / "steamuser" / "AppData" / "Local" / "BattlEye"
    be_dir.mkdir(parents=True)
    (be_dir / "dayz").write_text("UserConsentReceived=0\nOtherFlag=abc\n", encoding="utf-8")

    r1 = mod.apply_eula_acceptance(pfx, game)
    assert r1["files_updated"] >= 5
    assert "UserConsentReceived=1" in (be_dir / "dayz").read_text()
    assert "OtherFlag=abc" in (be_dir / "dayz").read_text()
    assert "DoNotAsk=1" in (be_dir / "Privacy" / "dayz").read_text()
    assert (be_dir / "EULA" / "dayz-en-US.txt").read_text() == "TEST EULA TEXT"
    ini_txt = ini.read_text()
    assert "PrivacyBox=2" in ini_txt and "CustomKey=keepme" in ini_txt and "GameID=dayz" in ini_txt

    r2 = mod.apply_eula_acceptance(pfx, game)
    assert r2["files_updated"] == r1["files_updated"] - 1  # ini unchanged on 2nd run


def test_discover_explicit_and_steam_root(tmp_path):
    root = tmp_path / "Steam"
    pfx = root / "steamapps" / "compatdata" / "221100" / "pfx"
    game = root / "steamapps" / "common" / "DayZ"
    pfx.mkdir(parents=True)
    game.mkdir(parents=True)
    prefixes, games = mod.discover(None, [str(root)])
    assert pfx in prefixes and game in games
