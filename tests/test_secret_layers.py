"""兩層掃描都要跑，任何一層找到都算不過；自家規則補上連線字串與簽章密鑰"""

import secrets
import shutil
import subprocess

import pytest

from dash_devtools.hooks import pre_push
from dash_devtools.hooks.pre_commit import find_secrets

RAND = secrets.token_hex(24)
CONN = "postgres" + f"ql://app:{secrets.token_urlsafe(18)}@ep-cool-1234.ap-southeast-1.aws.neon.tech/neondb"


@pytest.mark.parametrize("text", [
    f'DATABASE_URL="{CONN}"',
    f"DATABASE_URL={CONN}",
    CONN.replace("postgresql://", "postgresql+asyncpg://"),
    CONN.replace("postgresql://", "mongodb+srv://"),
    CONN.replace("postgresql://app", "rediss://default"),
    f"LOGTO_COOKIE_SECRET={RAND}",
    f'const cookieSecret = "{RAND}"',
    f"NUXT_SESSION_PASSWORD: '{RAND}'",
    f"JWT_SECRET={RAND}",
])
def test_detects(text):
    assert find_secrets(text, "a.ts")


@pytest.mark.parametrize("text", [
    "postgres" + "ql://user:password@host/db",
    "postgres" + "ql://unused:unusedpass@example.invalid/db",
    "postgres" + "ql://postgres:postgres@localhost:5432/app",
    "DATABASE_URL=postgres" + "ql+asyncpg://${USER}:${PASS}@${HOST}/db",
    "cookieSecret = process.env.LOGTO_COOKIE_SECRET ?? requireEnvironmentValue",
    'sessionKey = "sukuyodo_profile"',
    "JWT_SECRET=your-secret-goes-here-0123456789abcdef",
    "-----BEGIN " + "PRIVATE KEY-----` 開頭的字串",
])
def test_ignores_placeholders(text):
    assert find_secrets(text, "a.ts") == {}


def test_local_rules_still_run_when_gitleaks_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(pre_push, "run_gitleaks_scan", lambda _path: {"passed": True, "issues": []})
    (tmp_path / "main.go").write_text(f'const dsn = "{CONN}"\n')
    result = pre_push.run_pre_push_check(str(tmp_path))
    assert result["passed"] is False
    assert result["engine"] == "gitleaks、本地規則"


@pytest.mark.skipif(not shutil.which("gitleaks"), reason="沒有安裝 gitleaks")
def test_gitleaks_scans_only_unpushed_commits(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True)
    git("init", "-q")
    leak = tmp_path / "a.py"
    leak.write_text(f'github_token = "ghp_{secrets.token_hex(18)}"\n')
    git("add", "a.py")
    git("commit", "-qm", "one")
    leak.write_text("x = 1\n")
    git("commit", "-qam", "two")
    # 後一個 commit 已經拿掉，但歷史會一起推出去，照樣要擋
    assert pre_push.run_gitleaks_scan(str(tmp_path))["passed"] is False
    # 已經在遠端的不再掃
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert pre_push.run_gitleaks_scan(str(tmp_path))["passed"] is True
