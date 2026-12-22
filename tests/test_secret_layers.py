"""推送前掃描：未推送的 commit 與專案現況都要掃，任何一部分沒跑成功都算不通過

密值全部在執行時隨機產生，檔案裡只有組合方式。
"""

import secrets
import shutil
import subprocess
import time

import pytest

from dash_devtools.hooks import pre_push
from dash_devtools.hooks.pre_commit import find_secrets

RAND = secrets.token_hex(24)
PASSWORD = "aB3" + secrets.token_urlsafe(15)
PG = "postgres" + "ql://"
HOST = "ep-cool-1234.ap-southeast-1.aws.neon.tech/neondb"
CONN = f"{PG}app:{PASSWORD}@{HOST}"
needs_gitleaks = pytest.mark.skipif(not shutil.which("gitleaks"), reason="沒有安裝 gitleaks")


class Repo:
    def __init__(self, path):
        self.path = path
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.path), "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, **files):
        for name, text in files.items():
            target = self.path / name.replace("__", "/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.git("add", "-A", "-f")
        self.git("commit", "-qm", "x")

    def scan(self, refs=None):
        return pre_push.run_pre_push_check(str(self.path), refs)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


@pytest.mark.parametrize("text", [
    f'DATABASE_URL="{CONN}"',
    f"DATABASE_URL={CONN}",
    CONN.replace(PG, "postgresql+asyncpg://"),
    CONN.replace(PG, "mongodb+srv://"),
    CONN.replace(PG, "mssql+pyodbc://"),
    f"mysql://root:Ab{'$'}9kQ@db/app",
    f"rediss://default:{PASSWORD}@cache.internal:6379",
    f"{PG}example:{PASSWORD}@localhost:5432/example",
    f"{PG}your-app:{PASSWORD}@db/app?x=changeme",
    f"https://deploy:{PASSWORD}@registry.internal/npm",
    f'headers = {{"Authorization": "Bearer {RAND}"}}',
    f"LOGTO_COOKIE_SECRET={RAND}",
    f'const cookieSecret = "{RAND}"',
    f"NUXT_SESSION_PASSWORD: '{RAND}'",
    f"JWT_SECRET={RAND}example",
    f"your_jwt_secret={RAND}",
    f"JWT_SECRET=a!{RAND}#",
])
def test_detects(text):
    assert find_secrets(text, "a.ts")


@pytest.mark.parametrize("text", [
    f"{PG}user:password@host/db",
    f"{PG}unused:unusedpass@example.invalid/db",
    f"{PG}postgres:postgres@localhost:5432/app",
    'url = "postgres' + 'ql://localhost:5432/app"\n\n@app.get("/")',
    "DATABASE_URL=postgresql+asyncpg://${USER}:${PASS}@${HOST}/db",
    "cookieSecret = process.env.LOGTO_COOKIE_SECRET ?? requireEnvironmentValue",
    'sessionKey = "sukuyodo_profile"',
    "JWT_SECRET=your-secret-goes-here-0123456789abcdef",
    "Authorization: Bearer <token>",
    "authorization: `Bearer ${token}`",
    "https://example.com:8080/a@b",
    "-----BEGIN " + "PRIVATE KEY-----` 開頭的字串",
])
def test_ignores_placeholders(text):
    assert find_secrets(text, "a.ts") == {}


@pytest.mark.parametrize("text", [
    ("postgres" + "://\n") * 60_000,
    "postgres" + "://" + "a" * 500_000,
    "auth" * 60_000,
    "https://" + "a:" * 100_000,
    "authorization: bearer " + "a" * 300_000,
], ids=["scheme-lines", "long-user", "auth-run", "colons", "bearer"])
def test_patterns_stay_fast(text):
    start = time.perf_counter()
    find_secrets(text, "a.txt")
    assert time.perf_counter() - start < 3


@pytest.mark.parametrize("name", [
    "main.go", ".env", ".env.production", "Dockerfile", "prod.tfvars", "deploy.rb", "settings.xml", "Makefile", "app__config.php",
])
def test_scans_every_text_file(repo, name):
    repo.commit(**{name: f'dsn = "{CONN}"\n', ".gitignore": ".env*\n"})
    assert repo.scan()["passed"] is False


def test_binary_and_lock_files_are_skipped(repo):
    (repo.path / "a.dat").write_bytes(b"\0" + CONN.encode())
    repo.commit(**{"package-lock.json": f'"{CONN}"\n'})
    assert repo.scan()["passed"] is True


def test_undecodable_byte_does_not_skip_the_file(tmp_path):
    (tmp_path / "dump.sql").write_bytes(b"-- \xe9\n" + CONN.encode())
    assert pre_push.run_pre_push_check(str(tmp_path))["passed"] is False


def test_secret_removed_by_a_later_commit_is_still_found(repo):
    repo.commit(**{"db.ts": f'const u = "{CONN}"\n'})
    repo.commit(**{"db.ts": "const u = process.env.DATABASE_URL\n"})
    result = repo.scan()
    assert result["passed"] is False
    assert not any(PASSWORD in str(i) for i in result["issues"])
    # 已經在遠端的不再掃
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert repo.scan()["passed"] is True


def test_secret_added_in_a_merge_commit_is_found(repo):
    repo.commit(**{"a.txt": "1\n"})
    repo.git("checkout", "-qb", "side")
    repo.commit(**{"b.txt": "1\n"})
    repo.git("checkout", "-q", "main")
    repo.commit(**{"c.txt": "1\n"})
    repo.git("merge", "-q", "--no-commit", "side")
    repo.commit(**{"d.txt": CONN + "\n"})
    repo.git("rm", "-q", "d.txt")
    repo.git("commit", "-qm", "drop")
    assert repo.scan()["passed"] is False


def test_refs_from_the_hook_pick_the_pushed_branch_and_remote(repo):
    repo.commit(**{"a.txt": "1\n"})
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("checkout", "-qb", "feat")
    repo.commit(**{"d.txt": CONN + "\n"})
    sha = repo.git("rev-parse", "HEAD")
    repo.git("update-ref", "refs/remotes/backup/feat", "HEAD")
    repo.git("checkout", "-q", "main")
    assert repo.scan()["passed"] is True
    # 推的是別的分支，而且只在另一個遠端有
    assert repo.scan([f"{sha}:origin"])["passed"] is False


@pytest.mark.parametrize("ref", ["0123456789012345678901234567890123456789:origin", "HEAD:origin", "{sha}:--output=x"])
def test_bad_ref_fails_instead_of_passing(repo, ref):
    repo.commit(**{"a.txt": "1\n"})
    assert repo.scan([ref.format(sha=repo.git("rev-parse", "HEAD"))])["passed"] is False


def test_ref_cannot_smuggle_git_options(repo):
    repo.commit(**{"a.txt": "1\n"})
    target = repo.path / "written"
    assert repo.scan([f"--output={target}:origin"])["passed"] is False
    assert not target.exists()


@needs_gitleaks
def test_broken_gitleaks_config_fails_instead_of_passing(repo):
    repo.commit(**{"a.txt": "1\n", ".gitleaks.toml": "this is [ not toml\n"})
    result = repo.scan()
    assert result["passed"] is False
    assert "gitleaks" in str(result["issues"])


@needs_gitleaks
def test_gitleaks_runs_on_unpushed_commits(repo):
    repo.commit(**{"a.py": f'github_token = "ghp_{secrets.token_hex(18)}"\n'})
    result = repo.scan()
    assert result["engine"].startswith("gitleaks")
    assert result["passed"] is False


def test_repo_without_commits_and_plain_folder_do_not_crash(repo, tmp_path_factory):
    assert repo.scan()["passed"] is True
    assert pre_push.run_pre_push_check(str(tmp_path_factory.mktemp("plain")))["passed"] is True
