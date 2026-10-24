"""规范仓库：配置读写、规则文件发现、手动同步。

约定：
- 配置只有一个值：本地路径或 https 地址，存于 ~/.config/git-commit-review/standards
- 提交路径只读本地文件，从不联网；拉取只发生在 aicr rules setup / aicr rules sync
- 远程仓库由工具维护一份独占克隆，位于 ~/.local/share/git-commit-review/standards
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlparse

RULE_ID_RE = re.compile(r"<!--\s*rule:\s*([A-Za-z0-9_\-\.]+)\s*-->")

CONFIG_NAME = "standards"
RULES_DIR = "rules"
FALLBACK_RULES = ".ai-review/rules.md"
GIT_TIMEOUT = 30.0
_URL_PREFIXES = ("http://", "https://", "ssh://", "git@")


class StandardsError(Exception):
    """规范仓库配置或同步失败。"""


@dataclass
class StandardsInfo:
    target: str
    path: Path
    kind: str  # local / remote
    files: List[str] = field(default_factory=list)
    rule_count: int = 0
    sha: Optional[str] = None
    dirty: bool = False

    @property
    def label(self) -> str:
        name = _project_name(self.target, self.path)
        if self.sha:
            name += f"@{self.sha}"
        if self.dirty:
            name += "(有未提交改动)"
        return name


@dataclass
class SyncResult:
    before_sha: Optional[str]
    after_sha: Optional[str]
    before_rules: int
    after_rules: int
    changed_files: List[str] = field(default_factory=list)


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "git-commit-review" / CONFIG_NAME


def read_target() -> Optional[str]:
    path = config_path()
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        value = line.strip()
        if value and not value.startswith("#"):
            return value
    return None


def write_target(target: str) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(target.strip() + "\n", encoding="utf-8")
    return path


def clear_target() -> bool:
    path = config_path()
    if not path.exists():
        return False
    path.unlink()
    return True


def is_url(target: str) -> bool:
    return target.strip().lower().startswith(_URL_PREFIXES)


def repo_path(target: str) -> Path:
    if is_url(target):
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        return Path(base) / "git-commit-review" / "standards" / _url_key(target)
    return Path(target).expanduser()


def load(target: str) -> Tuple[StandardsInfo, List[Path]]:
    """加载已配置的规范仓库，不做任何网络操作。"""
    path = repo_path(target)
    if not path.is_dir():
        if is_url(target):
            raise StandardsError(f"规范仓库尚未克隆到本地，请执行：aicr rules sync")
        raise StandardsError(f"规范仓库路径不存在: {path}")

    files = discover(path)
    return _info(target, path, files), files


def setup(target: str) -> Tuple[StandardsInfo, List[Path]]:
    """保存配置并校验规则文件；远程仓库首次会 clone。"""
    target = target.strip()
    if not target:
        raise StandardsError("请传入本地路径或 https 地址")
    if target.lower().startswith("http://"):
        raise StandardsError("只支持 https 地址")

    path = repo_path(target)
    if is_url(target):
        if not path.exists():
            _clone(target, path)
    elif not path.exists():
        raise StandardsError(f"路径不存在: {path}")
    elif not path.is_dir():
        raise StandardsError(f"不是目录: {path}")

    files = discover(path)
    write_target(target)
    return _info(target, path, files), files


def sync(target: str) -> SyncResult:
    """手动更新本地规范仓库：远程用独占克隆，本地路径只做 fast-forward 拉取。"""
    path = repo_path(target)

    if is_url(target) and not path.exists():
        _clone(target, path)
        return SyncResult(
            before_sha=None,
            after_sha=_head(path),
            before_rules=0,
            after_rules=count_rules(path),
        )

    if not path.is_dir():
        raise StandardsError(f"规范仓库路径不存在: {path}")
    if not is_git_repo(path):
        raise StandardsError(f"{path} 不是 git 仓库，无法同步")

    before_sha = _head(path)
    before_rules = count_rules(path)
    _run_git(path, "pull", "--ff-only")

    after_sha = _head(path)
    return SyncResult(
        before_sha=before_sha,
        after_sha=after_sha,
        before_rules=before_rules,
        after_rules=count_rules(path),
        changed_files=_changed_files(path, before_sha, after_sha),
    )


def discover(repo: Path) -> List[Path]:
    rules_dir = repo / RULES_DIR
    if rules_dir.is_dir():
        files = sorted(item for item in rules_dir.glob("*.md") if item.is_file())
        if files:
            return files
    fallback = repo / FALLBACK_RULES
    if fallback.is_file():
        return [fallback]
    raise StandardsError(
        f"{repo} 下没有规则文件：需要 {RULES_DIR}/*.md 或 {FALLBACK_RULES}"
    )


def count_rules(repo: Path) -> int:
    try:
        files = discover(repo)
    except StandardsError:
        return 0
    rule_ids = set()
    for path in files:
        try:
            rule_ids.update(RULE_ID_RE.findall(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return len(rule_ids)


def is_git_repo(path: Path) -> bool:
    try:
        _run_git(path, "rev-parse", "--show-toplevel")
    except StandardsError:
        return False
    return True


def _info(target: str, path: Path, files: List[Path]) -> StandardsInfo:
    return StandardsInfo(
        target=target,
        path=path,
        kind="remote" if is_url(target) else "local",
        files=[_relative(path, item) for item in files],
        rule_count=count_rules(path),
        sha=_head(path),
        dirty=_dirty(path),
    )


def _clone(target: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", target, str(path)],
            capture_output=True,
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StandardsError(f"git clone 失败: {exc}") from exc
    if proc.returncode != 0:
        shutil.rmtree(path, ignore_errors=True)
        raise StandardsError(
            "git clone 失败: " + proc.stderr.decode("utf-8", "replace").strip()[:400]
        )


def _run_git(path: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(path),
            capture_output=True,
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StandardsError(f"git {' '.join(args)} 失败: {exc}") from exc
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip() or "未知错误"
        raise StandardsError(f"git {' '.join(args)} 失败: {message[:400]}")
    return proc.stdout.decode("utf-8", "replace")


def _head(path: Path) -> Optional[str]:
    try:
        return _run_git(path, "rev-parse", "--short", "HEAD").strip() or None
    except StandardsError:
        return None


def _dirty(path: Path) -> bool:
    try:
        return bool(_run_git(path, "status", "--porcelain").strip())
    except StandardsError:
        return False


def _changed_files(path: Path, before: Optional[str], after: Optional[str]) -> List[str]:
    if not before or not after or before == after:
        return []
    try:
        output = _run_git(path, "diff", "--name-only", before, after)
    except StandardsError:
        return []
    return [line.strip() for line in output.splitlines() if line.strip()]


def _relative(repo: Path, path: Path) -> str:
    try:
        return str(path.relative_to(repo))
    except ValueError:
        return str(path)


def _url_key(target: str) -> str:
    return hashlib.sha1(target.encode("utf-8")).hexdigest()[:16]


def _project_name(target: str, path: Path) -> str:
    if is_url(target):
        name = Path(urlparse(target).path).stem
        return name or "standards"
    return path.name or "standards"
