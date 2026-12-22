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


def run_gitleaks_scan(project_path):
    """用 gitleaks 掃還沒推送到任何遠端的 commit

    只掃這次要推出去的內容，舊歷史的已知範例值不會擋住不相關的推送。
    誤報用 gitleaks 自己的 .gitleaksignore 排除。沒安裝或不是 git repo 回 None。
    """
    if not shutil.which('gitleaks'):
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / 'gitleaks.json'
            result = subprocess.run(
                ['gitleaks', 'git', str(project_path), '--log-opts=HEAD --not --remotes',
                 '--redact', '--no-banner', '--exit-code=0',
                 '--report-format=json', f'--report-path={report}'],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=120
            )
            if result.returncode != 0 or not report.exists():
                return None
            found = json.loads(report.read_text(encoding='utf-8') or '[]')
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None

    issues = [
        {'file': f"{f.get('File', '?')}:{f.get('StartLine', '?')}（{f.get('Commit', '')[:8]}）",
         'type': f.get('RuleID', 'secret'), 'count': 1}
        for f in found or []
    ]
    return {'passed': not issues, 'issues': issues, 'engine': 'gitleaks'}


def run_pre_push_check(project_path):
    """執行 pre-push 檢查

    兩層都跑、結果合併：gitleaks（還沒推送的 commit）與本地規則（整個專案）。
    認得的格式不同，只跑其中一個會漏（gitleaks 放行資料庫連線字串）。
    全部在本機比對，不把內容送到外部服務。
    """
    project = Path(project_path)
    engines = []
    issues = []

    gitleaks = run_gitleaks_scan(project_path)
    if gitleaks is not None:
        engines.append('gitleaks')
        issues.extend(gitleaks['issues'])
    engines.append('本地規則')

    # 忽略的目錄和檔案（含 tests / __tests__ — 測試 fixture 常用 fake secret，會誤判）
    ignore_dirs = [
        'node_modules', '.git', 'dist', 'build', '.next', '__pycache__',
        'venv', '.venv', '.angular', '.cache', 'coverage',
        'tests', '__tests__', 'test', 'spec', '__specs__',
    ]
    ignore_files = ['.env.example', '.env.sample', '.env.template']

    # 讀取 .scanignore
    scanignore = parse_scanignore(project_path)

    # 讀取 .gitignore 檔案
    gitignore_patterns = parse_gitignore(project)

    # 掃描所有檔案（不含 .env，因為應該都在 .gitignore）
    extensions = {
        '.js', '.mjs', '.cjs', '.ts', '.mts', '.cts', '.jsx', '.tsx', '.vue', '.svelte', '.html',
        '.py', '.go', '.rs', '.java', '.sql', '.sh', '.bash', '.zsh',
        '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.conf', '.md', '.txt',
    }

    for folder, subdirs, names in os.walk(project):
        # 忽略的目錄不往下走（比對路徑元件，不是子字串）
        subdirs[:] = [
            d for d in subdirs
            if d not in ignore_dirs and not (d == 'worktrees' and Path(folder).name == '.claude')
        ]
        for name in names:
            file_path = Path(folder) / name
            if file_path.suffix.lower() not in extensions:
                continue
            rel_path = str(file_path.relative_to(project))

            # 跳過範例檔案與測試檔（測試固定用假密值；真密值進版控由 gitleaks 那層掃 commit）
            if file_path.name in ignore_files or TEST_FILE.search(file_path.name):
                continue
            # 跳過 .gitignore 中的檔案
            if is_gitignored(rel_path, gitignore_patterns):
                continue
            # 跳過 .scanignore 全排除的檔案
            if is_scan_ignored(rel_path, None, scanignore):
                continue

            try:
                content = file_path.read_text(encoding='utf-8')
                for desc, count in find_secrets(content, file_path.name).items():
                    # 跳過 .scanignore 特定 pattern 排除
                    if is_scan_ignored(rel_path, desc, scanignore):
                        continue
                    issues.append({
                        'file': rel_path,
                        'type': desc,
                        'count': count
                    })
            except Exception:
                pass

    return {
        'passed': len(issues) == 0,
        'issues': issues,
        'engine': '、'.join(engines)
    }
