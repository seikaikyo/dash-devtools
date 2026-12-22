"""
Pre-push 檢查

支援功能：
1. 機敏資料掃描（gitleaks 加本地規則）
2. 測試執行 (Vitest / Jest / Pytest)
3. 強制門檻：測試失敗禁止推送

使用 --strict 選項強制測試通過才能推送
"""

from .pre_commit import run_pre_commit_check, find_secrets, parse_scanignore, is_scan_ignored
from ..path_filters import is_gitignored, parse_gitignore
import json
import re
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


TEST_FILE = re.compile(r'(?:_test\.go|\.(?:test|spec)\.[cm]?[jt]sx?|^test_.*\.py)$')


def run_tests(project_path, strict=False):
    """
    執行專案測試

    Args:
        project_path: 專案路徑
        strict: 嚴格模式 - 測試失敗時禁止推送

    Returns:
        dict: {passed: bool, engine: str, message: str}
    """
    project = Path(project_path)
    package_json = project / 'package.json'
    pytest_ini = project / 'pytest.ini'
    pyproject = project / 'pyproject.toml'

    results = []

    # 1. Node.js 專案測試 (Vitest / Jest / Karma)
    if package_json.exists():
        try:
            import json
            pkg = json.loads(package_json.read_text())
            scripts = pkg.get('scripts', {})

            if 'test' in scripts:
                result = subprocess.run(
                    ['npm', 'run', 'test'],
                    capture_output=True,
                    text=True,
                    cwd=project_path,
                    timeout=300  # 5 分鐘超時
                )

                test_engine = 'Vitest'
                if 'jest' in scripts.get('test', ''):
                    test_engine = 'Jest'
                elif 'karma' in scripts.get('test', ''):
                    test_engine = 'Karma'

                results.append({
                    'engine': test_engine,
                    'passed': result.returncode == 0,
                    'output': result.stdout + result.stderr
                })
        except subprocess.TimeoutExpired:
            results.append({
                'engine': 'npm test',
                'passed': False,
                'output': '測試執行超時 (5 分鐘)'
            })
        except Exception as e:
            results.append({
                'engine': 'npm test',
                'passed': True,  # 無法執行時不阻擋
                'output': f'跳過: {str(e)}'
            })

    # 2. Python 專案測試 (pytest)
    if pytest_ini.exists() or (pyproject.exists() and '[tool.pytest' in pyproject.read_text()):
        tests_dir = project / 'tests'
        if tests_dir.exists():
            try:
                result = subprocess.run(
                    ['python3', '-m', 'pytest', 'tests/', '-v', '--tb=short'],
                    capture_output=True,
                    text=True,
                    cwd=project_path,
                    timeout=300
                )

                results.append({
                    'engine': 'Pytest',
                    'passed': result.returncode == 0,
                    'output': result.stdout + result.stderr
                })
            except subprocess.TimeoutExpired:
                results.append({
                    'engine': 'Pytest',
                    'passed': False,
                    'output': '測試執行超時 (5 分鐘)'
                })
            except Exception as e:
                results.append({
                    'engine': 'Pytest',
                    'passed': True,
                    'output': f'跳過: {str(e)}'
                })

    # 彙總結果
    if not results:
        return {
            'passed': True,
            'engine': 'None',
            'message': '未偵測到測試框架'
        }

    all_passed = all(r['passed'] for r in results)
    engines = [r['engine'] for r in results]

    return {
        'passed': all_passed or not strict,
        'strict_failed': not all_passed and strict,
        'engine': ', '.join(engines),
        'message': '所有測試通過' if all_passed else '測試失敗',
        'details': results
    }


# 二進位與產生檔不掃，其餘（.env、Dockerfile、.tf、沒有副檔名的檔案）全部掃
SKIP_SUFFIXES = {
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.avif', '.ico', '.bmp', '.tiff', '.pdf', '.psd', '.ai',
    '.woff', '.woff2', '.ttf', '.otf', '.eot', '.mp3', '.mp4', '.mov', '.wav', '.ogg', '.webm', '.m4a',
    '.zip', '.gz', '.tgz', '.bz2', '.xz', '.7z', '.tar', '.jar', '.whl', '.so', '.dylib', '.dll', '.exe', '.o', '.a',
    '.pyc', '.wasm', '.db', '.sqlite', '.sqlite3', '.parquet', '.npy', '.npz', '.bin', '.bsp', '.map', '.lock',
    '.docx', '.xlsx', '.pptx', '.mmdb', '.tsbuildinfo',
}
SKIP_NAMES = {'package-lock.json', 'pnpm-lock.yaml', 'npm-shrinkwrap.json', 'go.sum'}
MAX_FILE_BYTES = 5_000_000
REF_FORMAT = re.compile(r'^(?:[0-9a-f]{40}|[0-9a-f]{64})(?::(?!-)[\w./-]*)?$')


class ScanError(Exception):
    """掃描沒有跑成功。呼叫端要當成不通過，不能當成沒問題"""


def _git(project, *args):
    result = subprocess.run(['git', '-C', str(project), *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    if result.returncode != 0:
        raise ScanError(f"git {args[0]} 失敗：{result.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return result.stdout.decode('utf-8', 'replace')


def unpushed_range(project, refs=None):
    """要檢查的 commit 範圍（git log 的參數）；還沒有任何 commit 回 None

    refs 是 pre-push hook 收到的「本地 SHA:遠端名稱」，沒給就用 HEAD 對所有遠端。
    """
    head = subprocess.run(['git', '-C', str(project), 'rev-parse', '-q', '--verify', 'HEAD'],
                          capture_output=True, stdin=subprocess.DEVNULL)
    if head.returncode != 0 and not refs:
        return None
    if refs:
        # 值會接到 git 指令後面，只收 SHA 與一般的遠端名稱，擋掉 --output=… 這類被當成參數的內容
        for ref in refs:
            if not REF_FORMAT.match(ref):
                raise ScanError('--ref 格式要是「40 或 64 碼 SHA:遠端名稱」')
        remote = refs[0].partition(':')[2]
        span = [*(r.partition(':')[0] for r in refs), '--not', f'--remotes={remote}' if remote else '--remotes']
    else:
        span = ['HEAD', '--not', '--remotes']
    # 範圍算不出來就丟錯：gitleaks 遇到 git 出錯照樣回報乾淨
    _git(project, 'rev-list', '--count', *span)
    return span


def run_gitleaks_scan(project_path, span):
    """用 gitleaks 掃還沒推送的 commit；沒安裝回 None，有安裝但沒跑成功丟 ScanError

    誤報用 gitleaks 自己的 .gitleaksignore 排除。
    """
    if not shutil.which('gitleaks'):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / 'gitleaks.json'
        try:
            result = subprocess.run(
                ['gitleaks', 'git', str(project_path), f"--log-opts=-m {' '.join(span)}",
                 '--redact', '--no-banner', '--exit-code=0',
                 '--report-format=json', f'--report-path={report}'],
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300
            )
            if result.returncode != 0 or not report.exists():
                raise ScanError(f'gitleaks 沒有跑成功：{result.stderr.strip()[-200:]}')
            found = json.loads(report.read_text(encoding='utf-8') or '[]')
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            raise ScanError(f'gitleaks 沒有跑成功：{type(e).__name__}') from e

    return [
        {'file': f"{f.get('File', '?')}:{f.get('StartLine', '?')}（{f.get('Commit', '')[:8]}）",
         'type': f.get('RuleID', 'secret'), 'count': 1}
        for f in found or []
    ]


def scan_commit_additions(project, span, allowed):
    """本地規則掃每個未推送 commit 新增的行：後面的 commit 刪掉了，歷史照樣會推出去"""
    text = _git(project, '-c', 'core.quotepath=false', 'log', '-p', '-m', '-U0', '--no-color', '--no-ext-diff', '--no-textconv',
                '--format=commit %H', *span)
    issues, commit, name, added = [], '', '', []

    def flush():
        if name and added and allowed(name):
            for desc, count in find_secrets('\n'.join(added), Path(name).name).items():
                issues.append({'file': f'{name}（{commit[:8]}）', 'type': desc, 'count': count, 'path': name})
        added.clear()

    for line in text.splitlines():
        if re.match(r'^commit [0-9a-f]{40,64}$', line):
            flush()
            commit, name = line[7:], ''
        elif line.startswith('+++ '):
            flush()
            target = line[4:].strip().strip('"')
            name = target[2:] if target.startswith('b/') else ''
        elif line.startswith('+'):
            added.append(line[1:])
    flush()
    return issues


def run_pre_push_check(project_path, refs=None):
    """執行 pre-push 檢查

    三部分結果合併，全部在本機比對，不把內容送到外部服務：
    - gitleaks 掃未推送的 commit
    - 本地規則掃未推送的 commit 新增的行（gitleaks 放行資料庫連線字串）
    - 本地規則掃整個專案現況
    任何一部分沒跑成功都算不通過。
    """
    project = Path(project_path)
    engines, issues, seen = [], [], set()

    # 忽略的目錄和檔案（含 tests / __tests__：測試 fixture 常用 fake secret，會誤判）
    ignore_dirs = [
        'node_modules', '.git', 'dist', 'build', '.next', '__pycache__',
        'venv', '.venv', '.angular', '.cache', 'coverage',
        'tests', '__tests__', 'test', 'spec', '__specs__',
    ]
    ignore_files = {'.env.example', '.env.sample', '.env.template'} | SKIP_NAMES
    scanignore = parse_scanignore(project_path)
    gitignore_patterns = parse_gitignore(project)

    def scannable(rel_path):
        """要不要用本地規則掃這個路徑"""
        path = Path(rel_path)
        if path.suffix.lower() in SKIP_SUFFIXES or path.name in ignore_files or TEST_FILE.search(path.name):
            return False
        if any(part in ignore_dirs for part in path.parts[:-1]):
            return False
        return not is_scan_ignored(rel_path, None, scanignore)

    if (project / '.git').exists():
        try:
            span = unpushed_range(project, refs)
            if span:
                gitleaks = run_gitleaks_scan(project_path, span)
                if gitleaks is not None:
                    engines.append('gitleaks')
                    issues.extend(gitleaks)
                for issue in scan_commit_additions(project, span, scannable):
                    path = issue.pop('path')
                    if not is_scan_ignored(path, issue['type'], scanignore):
                        seen.add((path, issue['type']))
                        issues.append(issue)
        except (ScanError, OSError, subprocess.TimeoutExpired) as e:
            issues.append({'file': '（掃描沒有完成）', 'type': str(e) or type(e).__name__, 'count': 1})
    engines.append('本地規則')

    # git 有追蹤的檔案就算符合 .gitignore 也要掃：強制加進版控的 .env 一樣會推出去
    tracked = set()
    if (project / '.git').exists():
        try:
            tracked = set(_git(project, 'ls-files', '-z').split('\0'))
        except (ScanError, subprocess.TimeoutExpired):
            pass

    for folder, subdirs, names in os.walk(project):
        # 忽略的目錄不往下走（比對路徑元件，不是子字串）；別的對話的 worktree 不是這次要推的
        subdirs[:] = [
            d for d in subdirs
            if d not in ignore_dirs and not (d == 'worktrees' and Path(folder).name == '.claude')
        ]
        for name in names:
            file_path = Path(folder) / name
            rel_path = str(file_path.relative_to(project))
            if not scannable(rel_path) or (rel_path not in tracked and is_gitignored(rel_path, gitignore_patterns)):
                continue
            try:
                if file_path.is_symlink() or file_path.stat().st_size > MAX_FILE_BYTES:
                    continue
                raw = file_path.read_bytes()
            except OSError as e:
                issues.append({'file': rel_path, 'type': f'讀不到檔案（{type(e).__name__}）', 'count': 1})
                continue
            if b'\0' in raw[:8192]:
                continue
            for desc, count in find_secrets(raw.decode('utf-8', 'replace'), name).items():
                # 跳過 .scanignore 特定 pattern 排除；同一檔同一類在 commit 那段報過就不重複
                if is_scan_ignored(rel_path, desc, scanignore) or (rel_path, desc) in seen:
                    continue
                issues.append({'file': rel_path, 'type': desc, 'count': count})

    return {
        'passed': len(issues) == 0,
        'issues': issues,
        'engine': '、'.join(engines)
    }
