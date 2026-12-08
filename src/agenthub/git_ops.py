"""Git worktree operations, path boundary matching, diff stats, and merge verification."""
from __future__ import annotations

import fnmatch
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .errors import HubError
from .i18n import tr

_MAX_DIFF_STAT_FILES = 100


def validate_revision(value: str, label: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", value):
        raise HubError("contract.invalid", tr("err.contract.revision", label=label))
    return value


def validate_branch_name(value: str, label: str) -> str:
    try:
        subprocess.run(
            ["git", "check-ref-format", "--branch", value],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise HubError("git.error", tr("err.git.branch_invalid", label=label, value=value)) from exc
    return value


def git_argv(repository: str, *args: str) -> list[str]:
    return ["git", "-c", "safe.directory=*", "-C", repository, *args]


def git(config: dict[str, Any], *args: str, cwd: str | None = None, check: bool = True) -> str:
    repository = cwd or str(config["execution"]["repository"])
    result = subprocess.run(
        git_argv(repository, *args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and result.returncode:
        detail = result.stderr.strip() or str(result.returncode)
        raise HubError("git.error", tr("err.git.cmd_failed", args=" ".join(args), detail=detail))
    return result.stdout.strip()


def git_ok(config: dict[str, Any], *args: str, cwd: str | None = None) -> bool:
    repository = cwd or str(config["execution"]["repository"])
    result = subprocess.run(
        git_argv(repository, *args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return result.returncode == 0


def changed_paths(config: dict[str, Any], base: str, commit: str, cwd: str) -> list[str]:
    result = subprocess.run(
        git_argv(cwd, "diff", "--no-renames", "--name-only", "-z", f"{base}..{commit}"),
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise HubError("git.error", tr("err.git.diff_read"))
    try:
        raw = result.stdout.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise HubError("git.error", tr("err.git.diff_utf8")) from exc
    if raw and not raw.endswith("\0"):
        raise HubError("git.error", tr("err.git.diff_nul"))
    return raw[:-1].split("\0") if raw else []


def diff_stats(config: dict[str, Any], base: str, commit: str, cwd: str) -> dict[str, Any]:
    """Collect deterministic diff numstat telemetry for a submission."""
    result = subprocess.run(
        git_argv(cwd, "diff", "--no-renames", "--numstat", "-z", f"{base}..{commit}"),
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise HubError("git.error", tr("err.git.numstat", base=base, commit=commit))
    try:
        raw = result.stdout.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise HubError("git.error", tr("err.git.diff_utf8")) from exc
    entries: list[dict[str, Any]] = []
    total_insertions = 0
    total_deletions = 0
    if raw:
        if not raw.endswith("\0"):
            raise HubError("git.error", tr("err.git.diff_nul"))
        for record_str in raw[:-1].split("\0"):
            if not record_str:
                continue
            parts = record_str.split("\t", 2)
            if len(parts) != 3:
                continue
            ins_raw, del_raw, path = parts
            is_binary = ins_raw == "-" or del_raw == "-"
            ins = None if is_binary else int(ins_raw)
            dels = None if is_binary else int(del_raw)
            if ins is not None:
                total_insertions += ins
            if dels is not None:
                total_deletions += dels
            entries.append({
                "path": path,
                "insertions": ins,
                "deletions": dels,
                "binary": is_binary,
            })
    summary: dict[str, Any] = {
        "files_changed": len(entries),
        "insertions": total_insertions,
        "deletions": total_deletions,
        "files": entries[:_MAX_DIFF_STAT_FILES],
    }
    if len(entries) > _MAX_DIFF_STAT_FILES:
        summary["truncated"] = True
    return summary


def glob_prefix_parts(pattern: str) -> list[str]:
    parts: list[str] = []
    for part in pattern.removeprefix("./").split("/"):
        if any(char in part for char in "*?["):
            break
        parts.append(part)
    return parts


def normalized_git_path(path: str) -> str:
    return os.path.normcase(path.removeprefix("./")).replace(os.sep, "/")


def path_matches(path: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(normalized_git_path(path), normalized_git_path(pattern))


def path_patterns_overlap(left: str, right: str) -> bool:
    """Conservative test for whether two allowed_paths patterns can match one path."""
    left = normalized_git_path(left)
    right = normalized_git_path(right)
    if left == right:
        return True
    left_glob = any(char in left for char in "*?[")
    right_glob = any(char in right for char in "*?[")
    if not left_glob:
        return path_matches(left, right)
    if not right_glob:
        return path_matches(right, left)
    left_parts = glob_prefix_parts(left)
    right_parts = glob_prefix_parts(right)
    shared = min(len(left_parts), len(right_parts))
    return left_parts[:shared] == right_parts[:shared]


def task_worktree_path(config: dict[str, Any], task_id: str) -> str:
    """Resolve a task's worktree without letting the task ID escape worktree_root."""
    root_value = config.get("execution", {}).get("worktree_root")
    if not root_value:
        raise HubError("config.invalid", tr("err.config.no_worktree_root"))
    if task_id in {".", ".."} or task_id.startswith(".") or any(char in task_id for char in "/\\\0"):
        raise HubError("contract.invalid", tr("err.contract.worktree_name", task_id=task_id))
    root = Path(str(root_value)).expanduser().resolve()
    candidate = (root / task_id).resolve()
    if candidate != root / task_id or candidate.parent != root:
        raise HubError(
            "contract.invalid",
            tr("err.contract.worktree_escape", candidate=candidate, root=root),
        )
    return str(candidate)


def registered_worktrees(config: dict[str, Any]) -> list[dict[str, str | None]]:
    return parse_worktree_listing(git(config, "worktree", "list", "--porcelain", "-z"))


def expected_worktree(config: dict[str, Any], row: sqlite3.Row) -> Path:
    path = Path(row["worktree_path"]).expanduser().absolute()
    if path != Path(task_worktree_path(config, str(row["task_id"]))):
        raise HubError("git.error", tr("err.git.worktree_not_git", path=path))
    return path


def verify_task_worktree(
    config: dict[str, Any], row: sqlite3.Row, entries: list[dict[str, str | None]] | None = None
) -> Path:
    path = expected_worktree(config, row)
    branch = row["branch"]
    if entries is None:
        entries = registered_worktrees(config)
    if not (path / ".git").is_file() or not any(
        Path(str(entry["path"])).resolve() == path and entry["branch"] == branch for entry in entries
    ):
        raise HubError("git.error", tr("err.git.worktree_not_git", path=path))
    repository = Path(str(config["execution"]["repository"])).resolve()
    common = (repository / git(config, "rev-parse", "--git-common-dir")).resolve()
    worktree_common = (path / git(config, "rev-parse", "--git-common-dir", cwd=str(path))).resolve()
    if common != worktree_common:
        raise HubError("git.error", tr("err.git.worktree_not_git", path=path))
    current = git(config, "branch", "--show-current", cwd=str(path))
    if current != branch:
        raise HubError("git.error", tr("err.git.worktree_branch", current=current, expected=branch))
    return path


def ensure_worktree(config: dict[str, Any], row: sqlite3.Row, *, check_base: bool = False) -> None:
    path = expected_worktree(config, row)
    if path.exists():
        verify_task_worktree(config, row)
        if check_base:
            _verify_resume_base(config, row, "HEAD", cwd=str(path))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    branch_ref = f"refs/heads/{row['branch']}"
    branch_exists = bool(git(config, "show-ref", "--verify", branch_ref, check=False))
    if check_base and branch_exists:
        _verify_resume_base(config, row, branch_ref)
    args = ["worktree", "add"]
    if not branch_exists:
        args.extend(["-b", row["branch"]])
    args.extend([str(path), row["branch"] if branch_exists else row["base_commit"]])
    git(config, *args)


def _verify_resume_base(
    config: dict[str, Any], row: sqlite3.Row, ref: str, *, cwd: str | None = None,
) -> None:
    base = row["base_commit"]
    if row["claim_generation"] == 0:
        valid = git(config, "rev-parse", "--verify", ref, cwd=cwd) == base
        if valid and cwd is not None:
            valid = not git(config, "status", "--porcelain", cwd=cwd)
    else:
        valid = git_ok(config, "merge-base", "--is-ancestor", base, ref, cwd=cwd)
    if not valid:
        raise HubError("git.error", tr("err.git.chain_worktree_base", task_id=row["task_id"], base=base))


def repository_snapshot(config: dict[str, Any]) -> dict[str, Any]:
    return {
        "head": git(config, "rev-parse", "HEAD"),
        "branch": git(config, "branch", "--show-current", check=False),
        "dirty_entries": len(git(config, "status", "--porcelain").splitlines()),
    }


def parse_worktree_listing(text: str) -> list[dict[str, str | None]]:
    """Parse `git worktree list --porcelain` into one dict per registered worktree."""
    entries: list[dict[str, str | None]] = []
    current: dict[str, str | None] | None = None
    for line in (text.split("\0") if "\0" in text else text.splitlines()):
        if line.startswith("worktree "):
            current = {"path": line[len("worktree ") :], "branch": None, "head": None}
            entries.append(current)
        elif current is not None and line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :]
        elif current is not None and line.startswith("branch "):
            current["branch"] = line[len("branch ") :].removeprefix("refs/heads/")
        elif current is not None and (line == "locked" or line.startswith("locked ")):
            current["locked"] = line
    return entries


def remove_verified_branch(config: dict[str, Any], branch: str, commit: str, target: str) -> bool:
    if not branch.startswith("agenthub/") or branch == target:
        return False
    if any(entry["branch"] == branch for entry in registered_worktrees(config)):
        return False
    ref = f"refs/heads/{branch}"
    if git(config, "rev-parse", "--verify", ref, check=False) != commit:
        return False
    git(config, "update-ref", "-d", ref, commit)
    return True


def checked_worktree_for_close(config: dict[str, Any], row: sqlite3.Row, commit: str) -> Path | None:
    worktree = expected_worktree(config, row)
    if not worktree.exists():
        return None
    verify_task_worktree(config, row)
    if git(config, "status", "--porcelain", cwd=str(worktree)):
        raise HubError("git.error", tr("err.git.close_dirty"))
    head = git(config, "rev-parse", "HEAD", cwd=str(worktree))
    if head != commit:
        raise HubError("git.error", tr("err.git.close_head_mismatch", head=head, task_commit=commit))
    return worktree


def cleanup_closed_task(
    config: dict[str, Any], worktree: Path | None, branch: str, commit: str, target: str, *, remove_branch: bool,
) -> list[str]:
    errors: list[str] = []
    if worktree is not None:
        try:
            git(config, "worktree", "remove", str(worktree))
        except (HubError, OSError) as exc:
            errors.append(f"worktree: {exc}")
    if remove_branch and branch != target:
        try:
            if git(config, "show-ref", "--verify", f"refs/heads/{branch}", check=False):
                if not remove_verified_branch(config, branch, commit, target):
                    errors.append(f"branch: {branch} left in place")
        except (HubError, OSError) as exc:
            errors.append(f"branch: {exc}")
    return errors


def target_commit(config: dict[str, Any], merge_commit: str, target_branch: str) -> str:
    commit = git(config, "rev-parse", "--verify", f"{merge_commit}^{{commit}}")
    head = git(config, "rev-parse", "--verify", f"refs/heads/{target_branch}^{{commit}}")
    if head != commit:
        raise HubError("git.error", tr("err.git.close_head", target_branch=target_branch))
    return commit


def target_contains_patch(config: dict[str, Any], base: str, task: str, target: str) -> bool:
    repository = str(config["execution"]["repository"])
    patch_args = ("diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv", base, task)
    patch = subprocess.run(git_argv(repository, *patch_args), capture_output=True, check=False)
    if patch.returncode:
        raise HubError("git.error", tr("err.git.diff_read"))
    if not patch.stdout:
        return False
    with tempfile.TemporaryDirectory(prefix="agenthub-git-index-") as temp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / "index"))
        index = subprocess.run(git_argv(repository, "read-tree", target), env=env, capture_output=True, check=False)
        if index.returncode:
            raise HubError("git.error", tr("err.git.diff_read"))
        result = subprocess.run(
            git_argv(repository, "-c", "apply.ignoreWhitespace=no", "apply", "--cached", "--reverse", "--check",
                     "--whitespace=nowarn", "-"),
            env=env, input=patch.stdout, capture_output=True, check=False,
        )
    return result.returncode == 0


def _patch_id_for_diff(config: dict[str, Any], *diff_args: str) -> str:
    repository = str(config["execution"]["repository"])
    diff_proc = subprocess.run(
        git_argv(repository, *diff_args),
        capture_output=True,
        check=False,
    )
    if diff_proc.returncode:
        detail = diff_proc.stderr.decode("utf-8", errors="replace").strip() or str(diff_proc.returncode)
        raise HubError("git.error", tr("err.git.cmd_failed", args=" ".join(diff_args), detail=detail))
    if not diff_proc.stdout.strip():
        return ""
    pid_proc = subprocess.run(
        git_argv(repository, "patch-id", "--stable"),
        input=diff_proc.stdout,
        capture_output=True,
        check=False,
    )
    if pid_proc.returncode:
        detail = pid_proc.stderr.decode("utf-8", errors="replace").strip() or str(pid_proc.returncode)
        raise HubError("git.error", tr("err.git.cmd_failed", args="patch-id --stable", detail=detail))
    output = pid_proc.stdout.decode("utf-8", errors="replace").strip()
    return output.split()[0] if output else ""


def verify_merge_strategy(
    config: dict[str, Any],
    base_commit: str,
    task_commit: str,
    merge_commit: str,
    target_branch: str,
    strategy: str,
    allow_diverged: bool,
) -> dict[str, Any]:
    """Verify integration of an approved task commit under ancestor, squash, or rebase."""
    merge_commit = target_commit(config, merge_commit, target_branch)

    if strategy == "ancestor":
        if not git_ok(config, "merge-base", "--is-ancestor", task_commit, merge_commit):
            raise HubError(
                "git.error",
                tr("err.git.close_ancestor"),
                hint=tr("hint.close_squash"),
            )
        return {
            "merge_strategy": "ancestor",
            "patch_verified": True,
            "diverged": False,
            "allow_diverged": False,
        }

    if strategy == "squash":
        if merge_commit == base_commit:
            raise HubError("git.error", tr("err.git.close_squash_self"))
        task_patch_id = _patch_id_for_diff(
            config, "diff", "--no-renames", "--full-index", f"{base_commit}..{task_commit}"
        )
        has_parent = git_ok(config, "rev-parse", "--verify", f"{merge_commit}^")
        if has_parent:
            merge_patch_id = _patch_id_for_diff(
                config, "diff", "--no-renames", "--full-index", f"{merge_commit}^..{merge_commit}"
            )
        else:
            merge_patch_id = _patch_id_for_diff(
                config, "diff-tree", "--root", "-p", "--no-renames", "--full-index", merge_commit
            )
        matched = (bool(task_patch_id) and task_patch_id == merge_patch_id
                   and target_contains_patch(config, base_commit, task_commit, merge_commit))
        diverged = not matched
        if diverged and not allow_diverged:
            raise HubError(
                "git.error",
                tr("err.git.close_squash_diverged"),
                hint=tr("hint.close_allow_diverged"),
            )
        return {
            "merge_strategy": "squash",
            "patch_verified": matched,
            "diverged": diverged,
            "allow_diverged": bool(allow_diverged),
        }

    if strategy == "rebase":
        cherry_out = git(config, "cherry", merge_commit, task_commit, base_commit)
        unmatched = [line for line in cherry_out.splitlines() if line.startswith("+ ")]
        diverged = bool(unmatched) or not target_contains_patch(config, base_commit, task_commit, merge_commit)
        if diverged and not allow_diverged:
            raise HubError(
                "git.error",
                tr("err.git.close_rebase_diverged", target_branch=target_branch),
                hint=tr("hint.close_allow_diverged"),
            )
        return {
            "merge_strategy": "rebase",
            "patch_verified": not diverged,
            "diverged": diverged,
            "allow_diverged": bool(allow_diverged),
        }

    raise HubError("input.invalid", tr("err.input.merge_strategy", strategy=strategy))
