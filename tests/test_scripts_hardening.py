"""scripts/ 底下腳本的強化回歸測試

- 全域 hook 不得使用固定可猜的暫存檔路徑
- screenshot.js 預設要保留 Chrome sandbox
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / 'scripts'
PRE_PUSH = SCRIPTS_DIR / 'pre-push'
SCREENSHOT_JS = SCRIPTS_DIR / 'screenshot.js'


def test_pre_push_has_no_fixed_tmp_path():
    # v4 起兩支 hook 都不用暫存檔
    for hook in ('pre-push', 'pre-commit'):
        content = (SCRIPTS_DIR / hook).read_text(encoding='utf-8')
        assert '/tmp' not in content and 'mktemp' not in content, hook


def test_pre_push_syntax():
    result = subprocess.run(['bash', '-n', str(PRE_PUSH)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which('git') is None, reason='需要 git')
def test_pre_push_cleans_up_temp_files(tmp_path):
    """實跑 hook：暫存檔要落在 TMPDIR 且結束時被 trap 清掉"""
    repo = tmp_path / 'repo'
    repo.mkdir()
    env_base = {
        'PATH': os.environ['PATH'],
        'HOME': str(tmp_path / 'home'),
        'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'),
        'GIT_CONFIG_SYSTEM': '/dev/null',
    }
    (tmp_path / 'home').mkdir()

    def git(*args):
        subprocess.run(['git', *args], cwd=repo, check=True,
                       capture_output=True, env=env_base)

    git('init', '-q')
    git('config', 'user.email', 'test@example.com')
    git('config', 'user.name', 'test')
    (repo / 'a.txt').write_text('hello\n', encoding='utf-8')
    git('add', 'a.txt')
    git('commit', '-qm', 'chore: first')
    (repo / 'b.txt').write_text('world\n', encoding='utf-8')
    git('add', 'b.txt')
    git('commit', '-qm', 'chore: second')

    # 假的 dash 指令，讓 hook 走完整流程
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    stub = bin_dir / 'dash'
    stub.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    stub.chmod(0o755)

    tmpdir = tmp_path / 'tmp'
    tmpdir.mkdir()

    env = dict(env_base)
    env['PATH'] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    env['TMPDIR'] = str(tmpdir)

    result = subprocess.run(
        ['bash', str(PRE_PUSH)],
        cwd=repo, env=env, input='', capture_output=True, text=True, timeout=120
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert list(tmpdir.iterdir()) == [], '暫存檔沒有被清掉'
    assert not list(Path('/tmp').glob('dash_hook_*')), '仍在寫固定路徑暫存檔'
    assert not list(Path('/tmp').glob('dash_commit_*')), '仍在寫固定路徑暫存檔'


def test_screenshot_keeps_sandbox_by_default():
    content = SCREENSHOT_JS.read_text(encoding='utf-8')
    assert 'DASH_SCREENSHOT_NO_SANDBOX' in content
    # --no-sandbox 只能出現在顯式開啟的分支裡
    for line in content.splitlines():
        if '--no-sandbox' in line and not line.strip().startswith('*'):
            assert 'args.push' in line, f'sandbox 旗標不在環境變數分支內: {line}'
    assert "args: launchArgs()" in content


@pytest.mark.skipif(shutil.which('node') is None, reason='需要 node')
def test_screenshot_syntax():
    result = subprocess.run(['node', '--check', str(SCREENSHOT_JS)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def _make_vue_repo(tmp_path, track_node_modules):
    """建一個含 node_modules/.bin/vue-tsc 的測試 repo，執行時會寫標記檔"""
    repo = tmp_path / 'repo'
    repo.mkdir()
    (tmp_path / 'home').mkdir()
    env = {
        'PATH': os.environ['PATH'],
        'HOME': str(tmp_path / 'home'),
        'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'),
        'GIT_CONFIG_SYSTEM': '/dev/null',
    }

    def git(*args):
        subprocess.run(['git', *args], cwd=repo, check=True,
                       capture_output=True, env=env)

    marker = tmp_path / 'marker'
    git('init', '-q')
    git('config', 'user.email', 'test@example.com')
    git('config', 'user.name', 'test')
    (repo / 'package.json').write_text('{"devDependencies":{"vue-tsc":"1"}}\n', encoding='utf-8')
    (repo / 'tsconfig.json').write_text('{}\n', encoding='utf-8')
    bin_dir = repo / 'node_modules' / '.bin'
    bin_dir.mkdir(parents=True)
    tool = bin_dir / 'vue-tsc'
    tool.write_text(f'#!/bin/sh\necho ran > "{marker}"\nexit 0\n', encoding='utf-8')
    tool.chmod(0o755)
    git('add', 'package.json', 'tsconfig.json')
    if track_node_modules:
        git('add', '-f', 'node_modules/.bin/vue-tsc')
    git('commit', '-qm', 'chore: init')
    return repo, env, marker


def _run_pre_push(tmp_path, repo, env):
    stub_dir = tmp_path / 'stub'
    stub_dir.mkdir()
    stub = stub_dir / 'dash'
    stub.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    stub.chmod(0o755)
    run_env = dict(env)
    run_env['PATH'] = f"{stub_dir}{os.pathsep}{os.environ['PATH']}"
    run_env['TMPDIR'] = str(tmp_path)
    run_env['DASH_CMD'] = str(stub)
    run_env['PUSH_FAIL_LOG'] = str(tmp_path / 'failures.log')
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()
    # 真的推送時 git 會從標準輸入給每個分支一列
    return subprocess.run(['bash', str(PRE_PUSH), 'origin', 'url'], cwd=repo, env=run_env,
                          input=f'refs/heads/main {head} refs/heads/main {"0" * 40}\n', capture_output=True, text=True, timeout=120)


@pytest.mark.skipif(shutil.which('git') is None or shutil.which('npx') is None,
                    reason='需要 git 與 npx')
def test_pre_push_skips_tools_tracked_in_repo(tmp_path):
    """node_modules 跟著 repo 進版控時，不得執行裡面的程式"""
    repo, env, marker = _make_vue_repo(tmp_path, track_node_modules=True)
    result = _run_pre_push(tmp_path, repo, env)
    assert not marker.exists(), '執行了 repo 自帶的 node_modules/.bin/vue-tsc'
    assert result.returncode != 0, '版控內含 node_modules 應擋下 push'


@pytest.mark.skipif(shutil.which('git') is None or shutil.which('npx') is None,
                    reason='需要 git 與 npx')
def test_pre_push_still_runs_locally_installed_tools(tmp_path):
    """對照組：node_modules 是本機安裝（未進版控）時照常做型別檢查"""
    repo, env, marker = _make_vue_repo(tmp_path, track_node_modules=False)
    result = _run_pre_push(tmp_path, repo, env)
    assert marker.exists(), result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which('git') is None, reason='需要 git')
def test_vite_validator_skips_vue_tsc_tracked_in_repo(tmp_path):
    from dash_devtools.validators.frontend.vite import ViteValidator

    repo, _env, marker = _make_vue_repo(tmp_path, track_node_modules=True)
    validator = ViteValidator(repo)
    validator.check_vue_tsc()
    assert not marker.exists()
    assert 'skipped' in validator.result['checks']['vue_tsc']
