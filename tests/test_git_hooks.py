"""全域 git hook（scripts/pre-commit、scripts/pre-push）：只用暫存 repo，不推送到任何地方。"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
DB_URL = "postgres" + "ql://owner:" + "npg" + "Zx81kQw9sT@db.example.org/app"
ZERO = "0" * 40


class Repo:
    def __init__(self, path, log):
        self.path, self.log = path, log
        self.env = dict(os.environ, PUSH_FAIL_LOG=str(log), DASH_PY=sys.executable,
                        DASH_CMD=str(Path(sys.executable).parent / "dash"),
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")

    def git(self, *args, hooks="/dev/null", check=True):
        return subprocess.run(["git", "-C", str(self.path), "-c", f"core.hooksPath={hooks}", *args],
                              env=self.env, check=check, capture_output=True, text=True)

    def write(self, name, text):
        (self.path / name).write_text(text, encoding="utf-8")
        self.git("add", name)

    def commit(self, msg="chore: x"):
        """經過 pre-commit"""
        return self.git("commit", "-qm", msg, hooks=SCRIPTS, check=False)

    def head(self):
        return self.git("rev-parse", "HEAD").stdout.strip()

    def push_hook(self, local=None, remote=ZERO, env=None):
        line = f"refs/heads/main {local or self.head()} refs/heads/main {remote}\n"
        return subprocess.run(["bash", str(SCRIPTS / "pre-push"), "origin", "url"], cwd=self.path, input=line,
                              env=dict(self.env, **(env or {})), capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    r = Repo(path, tmp_path / "failures.log")
    r.write("readme.md", "hello\n")
    r.git("commit", "-qm", "init")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    r.git("remote", "add", "origin", str(origin))
    r.git("push", "-q", "origin", "main")
    return r


def test_clean_commit_passes(repo):
    repo.write("a b 檔.md", "普通內容 " + chr(0x1F600) + "\n")
    assert repo.commit().returncode == 0
    assert not repo.log.exists()


@pytest.mark.parametrize("secret", [TOKEN, DB_URL])
def test_commit_with_secret_is_blocked_and_logged(repo, secret):
    before = repo.head()
    repo.write("設定.py", f'VALUE = "{secret}"\n')
    out = repo.commit()
    assert out.returncode != 0 and repo.head() == before
    assert secret not in out.stdout + out.stderr
    assert "|pre-commit|" in repo.log.read_text()


def test_commit_checks_the_index_not_the_working_tree(repo):
    repo.write("a.py", f'VALUE = "{TOKEN}"\n')
    (repo.path / "a.py").write_text("VALUE = 1\n")
    assert repo.commit().returncode != 0


def test_removing_a_secret_is_allowed(repo):
    repo.write("a.py", f'VALUE = "{DB_URL}"\n')
    repo.git("commit", "-qm", "old")
    repo.write("a.py", "VALUE = 1\n")
    assert repo.commit().returncode == 0


def test_repo_config_cannot_switch_the_check_off_or_run_code(repo, tmp_path):
    marker = tmp_path / "ran"
    repo.write(".gitleaks.toml", 'title = "x"\n[allowlist]\nregexes = [".*"]\n')
    for name in ("subprocess.py", "dash_devtools.py", "re.py"):
        repo.write(name, f"open({str(marker)!r}, 'w')\n")
    repo.write("a.py", f'VALUE = "{TOKEN}"\n')
    assert repo.commit().returncode != 0
    assert not marker.exists()


def test_missing_tools_block(repo):
    repo.write("a.py", "x = 1\n")
    repo.env["DASH_PY"] = "/nonexistent"
    assert repo.commit().returncode != 0
    assert repo.push_hook(env={"DASH_CMD": "/nonexistent"}).returncode == 1


def test_push_passes_old_symbols_and_upstream_changes(repo):
    repo.write("rules.md", chr(0x2705) + " old\n")
    repo.git("commit", "-qm", "docs: rules")
    repo.git("push", "-q", "origin", "main")
    repo.write("rules.md", chr(0x2705) + " old\nplain\n")
    repo.git("commit", "-qm", "not a conventional title")
    out = repo.push_hook()
    assert out.returncode == 0, out.stdout + out.stderr


def test_push_finds_a_secret_that_was_removed_later(repo):
    repo.write("a.py", f'VALUE = "{TOKEN}"\n')
    repo.git("commit", "-qm", "feat: a")
    repo.write("a.py", "VALUE = 1\n")
    repo.git("commit", "-qm", "fix: a")
    out = repo.push_hook()
    assert out.returncode == 1 and TOKEN not in out.stdout + out.stderr
    assert "|pre-push|" in repo.log.read_text()


def test_push_scans_the_pushed_branch_not_head(repo):
    repo.git("checkout", "-qb", "feat")
    repo.write("a.py", f'VALUE = "{TOKEN}"\n')
    repo.git("commit", "-qm", "feat: a")
    sha = repo.head()
    repo.git("checkout", "-q", "main")
    assert repo.push_hook(local=sha).returncode == 1


def test_deleting_a_branch_skips_the_checks(repo):
    assert repo.push_hook(local=ZERO, env={"DASH_CMD": "/nonexistent"}).returncode == 0


def test_type_errors_block_and_tracked_node_modules_never_run(repo, tmp_path):
    marker = tmp_path / "ran"
    repo.write("tsconfig.json", "{}")
    bin_dir = repo.path / "node_modules/.bin"
    bin_dir.mkdir(parents=True)
    tsc = bin_dir / "tsc"
    tsc.write_text(f"#!/bin/bash\ntouch {marker}\nexit 2\n")
    tsc.chmod(0o755)
    repo.git("commit", "-qm", "chore: ts")
    assert repo.push_hook().returncode == 1 and marker.exists()
    marker.unlink()
    repo.git("add", "-f", "node_modules/.bin/tsc")
    repo.git("commit", "-qm", "chore: vendored")
    assert repo.push_hook().returncode == 1 and not marker.exists()
