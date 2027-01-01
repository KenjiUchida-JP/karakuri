"""配布対象を限定し、全ファイルの競合検査後にプロジェクトへ反映する。"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
from core.scripts.skill_links import apply_links, directory, plan_links

MANIFEST = ".harness/manifest.json"
VERSION = ".harness/VERSION"
# 反映中だけ存在する、変更前の内容と復旧に必要な記録。
BACKUP = ".harness/.update"
JOURNAL = BACKUP + "/journal.json"
# 退避の作成元と、今回使用するファイル名を記録する。
OWNER = BACKUP + "/owner"
OWNER_MARK = b"harness installer\n"
SKILLS = ("kickoff", "breakdown", "build", "release", "verify")
BLOCKS = ("AGENTS.md", "CLAUDE.md", ".gitignore")
SEEDS = (
    "README.md",
    "REVIEW.md",
    ".github/pull_request_template.md",
    ".claude/settings.json",
    "docs/PRODUCT.md",
    "docs/ARCHITECTURE.md",
    "docs/SECURITY.md",
    "docs/DESIGN.md",
    "docs/OPERATIONS.md",
)


def files():
    # ユーザーの作業ファイルやローカル設定を配布しない。
    yield VERSION, "VERSION"
    for name in (
        "GUIDE.md",
        "verify.md",
        "writing.md",
        "environment.md",
        "examples/security.yml",
        "agents/worker.md",
        "agents/planner.md",
        "models/claude.json",
        "models/codex.json",
        "models/grok.json",
        "scripts/check-setup",
        "scripts/doctor",
        "scripts/runtime",
        "scripts/security",
        "scripts/github_state.py",
        "scripts/queue_state.py",
        "scripts/claim",
        "scripts/next",
        "scripts/progress",
        "scripts/status",
        "scripts/sync-branch",
        "scripts/route",
        "scripts/knowledge",
        "scripts/skill_links.py",
        "scripts/sync-skills",
        "scripts/report",
        "scripts/report.html",
        "scripts/dashboard",
        "scripts/worktree",
        "scripts/worktree_state.py",
    ):
        yield ".harness/" + name, "core/" + name
    for skill in SKILLS:
        name = f"skills/{skill}/SKILL.md"
        yield ".agents/" + name, name
        if skill != "verify":
            name = f"skills/{skill}/agents/openai.yaml"
            yield ".agents/" + name, name
    yield (
        ".agents/skills/kickoff/scripts/check-docs.sh",
        "skills/kickoff/scripts/check-docs.sh",
    )
    for tool, ext in (("claude", "md"), ("codex", "toml"), ("grok", "md")):
        for role in ("worker", "planner"):
            name = f".{tool}/agents/{role}.{ext}"
            yield name, "templates/" + name
    for name in BLOCKS + SEEDS:
        yield name, "templates/" + name


def regular(root, name):
    path = directory(root, Path(name).parent) / Path(name).name
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"通常のファイル以外は変更できません: {name}")
    return path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_manifest(path):
    if not path.exists():
        return {}
    record = json.loads(path.read_bytes())
    if (
        not isinstance(record, dict)
        or record.get("format") != 1
        or not isinstance(record.get("files"), dict)
        or VERSION not in record["files"]
        or not all(
            isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
            for v in record["files"].values()
        )
    ):
        raise ValueError("配布記録の形式が不正です")
    return record["files"]


def block(name, current, incoming):
    def marker(kind):
        label = f"harness:{kind}"
        return (f"# {label}" if name == ".gitignore" else f"<!-- {label} -->").encode()

    start, end = marker("begin"), marker("end")
    new = b"\n".join([start, incoming.rstrip(), end])
    if start not in current and end not in current:
        sep = b"" if not current or current.endswith(b"\n") else b"\n"
        return None, new, current + sep + new + b"\n"
    if current.count(start) != 1 or current.count(end) != 1:
        raise ValueError(f"管理区間のマーカーを確認してください: {name}")
    left, right = current.index(start), current.index(end) + len(end)
    if (
        right <= left
        or (left and current[left - 1 : left] != b"\n")
        or current[right : right + 1] not in (b"", b"\n", b"\r")
    ):
        raise ValueError(f"管理区間が不正です: {name}")
    return current[left:right], new, current[:left] + new + current[right:]


def version(path):
    value = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("VERSION は X.Y.Z 形式で指定してください")
    return tuple(map(int, value.split(".")))


def plan(root, update):
    manifest = regular(root, MANIFEST)
    previous = read_manifest(manifest)
    installed = regular(root, VERSION)
    release = version(regular(SOURCE, "VERSION"))
    if previous:
        if (
            not installed.exists()
            or digest(installed.read_bytes()) != previous[VERSION]
        ):
            raise ValueError("導入済みの VERSION と配布記録が一致しません")
        if version(installed) > release:
            raise ValueError("古い版への更新はできません")
    elif update or installed.exists():
        raise ValueError(
            "導入済みの配布記録がありません。対象と実行方法を確認してください。"
        )
    elif installed.parent.exists() and any(
        path != root / BACKUP for path in installed.parent.iterdir()
    ):
        raise ValueError("既存の .harness に配布記録がないため、導入を中止します")

    changes = {}
    hashes = {}
    conflicts = []
    for name, source in files():
        dest = regular(root, name)
        src = regular(SOURCE, source)
        if not src.is_file():
            raise ValueError(f"配布ファイルがありません: {source}")
        if name in SEEDS or name == ".agents/skills/verify/SKILL.md":
            if previous:
                continue
            if dest.exists():
                print(f"KEEP  {name} (既存の設定を維持)")
                continue
            changes[dest] = (src.read_bytes(), 0o644)
            continue

        data = src.read_bytes()
        if source.startswith("core/") and source.endswith(".md"):
            # 共通 Skill の配置先は、配布元と導入先で異なる。
            data = data.replace(b"](../skills/", b"](../.agents/skills/")
        existing = current = dest.read_bytes() if dest.exists() else None
        result = data
        if name in BLOCKS:
            current, data, result = block(name, current or b"", data)
        hashes[name] = digest(data)
        old = previous.get(name)

        before = (dest.stat().st_mode & 0o777) if dest.exists() else 0o644
        mode = before
        if (source.startswith("core/scripts/") and not src.suffix) or name.endswith(
            ".sh"
        ):
            mode |= (mode & 0o444) >> 2
        local = old and current is not None and old == hashes[name]
        if current == data or local:
            if current != data:
                print(f"KEEP  {name} (プロジェクト側で変更済み)")
            if mode != before:
                changes[dest] = (existing, mode)
            continue
        if (current is not None and digest(current) != old) or (
            old and current is None
        ):
            conflicts.append(name)
            continue
        changes[dest] = (result, mode)

    if conflicts:
        raise ValueError("競合のため変更しません: " + ", ".join(conflicts))
    if previous and not update and previous != hashes:
        raise ValueError(
            "別の配布内容が導入済みです。--update --dry-run で確認してください"
        )
    links = plan_links(root, SKILLS)
    if previous != hashes:
        data = json.dumps({"format": 1, "files": hashes}, sort_keys=True, indent=4)
        changes[manifest] = ((data + "\n").encode(), 0o644)
    return changes, links


def write(path, data, mode, staging):
    """排他実行中は記録済みの一時ファイル名を順に再利用する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with staging.open("xb") as tmp:
        tmp.write(data)
    staging.chmod(mode)
    staging.replace(path)


def missing_folders(root, paths):
    """新しく作るディレクトリを、深いものから順に返す。"""
    folders = {
        folder
        for path in paths
        for folder in path.parents
        if root in folder.parents and not folder.exists()
    }
    return sorted(folders, key=lambda folder: len(folder.parts), reverse=True)


def apply(root, changes, links):
    """変更対象だけを退避してから反映する。失敗したら更新前の状態に戻す。"""
    backup = directory(root, BACKUP)
    entries: list[dict] = []
    record = {
        "files": entries,
        "links": {str(link.relative_to(root)): links[link] for link in links},
        "folders": [
            str(folder.relative_to(root))
            for folder in missing_folders(root, [*changes, *links, root / JOURNAL])
        ],
    }
    staging = backup / ("new-" + os.urandom(16).hex())
    saved = [str(i) for i, path in enumerate(changes) if path.exists()]
    try:
        backup.mkdir(mode=0o700, parents=True)
        # 復旧記録の作成前や削除後に中断しても、削除対象を限定できるようにする。
        names = "\n".join([staging.name, *saved])
        (root / OWNER).write_bytes(OWNER_MARK + names.encode("ascii"))
        for index, (path, (data, _)) in enumerate(changes.items()):
            entry = {
                "name": str(path.relative_to(root)),
                "before": None,
                "after": digest(data),
            }
            if path.exists():
                old = path.read_bytes()
                entry["before"] = digest(old)
                entry["mode"] = path.stat().st_mode & 0o777
                with (backup / str(index)).open("xb") as copy:
                    copy.write(old)
            entries.append(entry)
        # この記録がそろうまでは、既存のファイルを変更しない。
        write(root / JOURNAL, json.dumps(record).encode(), 0o600, staging)
        for path, (data, mode) in changes.items():
            write(path, data, mode, staging)
        apply_links(root, links, False)
    except BaseException:
        restore(root, record)
        raise
    discard(root)


@contextlib.contextmanager
def exclusive(root, dry_run):
    """同じ導入先への同時実行を防ぐ。強制終了してもロックは残らない。"""
    created = []
    if not root.exists():
        if dry_run:
            yield
            return
        created = [path for path in (root, *root.parents) if not path.exists()]
        root.mkdir(parents=True)
    folder = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(
                "同じ導入先で別のインストーラーが実行中です。完了後に再実行してください"
            ) from None
        yield
    except BaseException:
        with contextlib.suppress(OSError):
            for path in created:
                path.rmdir()
        raise
    finally:
        os.close(folder)


def backup_files(root):
    """退避したファイルを返す。インストーラー以外が作った可能性があれば停止する。"""
    folder = directory(root, BACKUP)
    if not folder.exists():
        return []
    files = sorted(folder.iterdir())
    owner = regular(root, OWNER)
    # 作成直後の中断では、空のディレクトリか空の owner だけが残る。
    if not files or (files == [owner] and not owner.stat().st_size):
        return files
    marker = owner.read_bytes() if owner in files else b""
    if marker.startswith(OWNER_MARK):
        names = marker[len(OWNER_MARK) :].decode("ascii").splitlines()
        allowed = {owner, root / JOURNAL}
        allowed.update(
            folder / name
            for name in names
            if re.fullmatch(r"[0-9]+|new-[0-9a-f]{32}", name)
        )
        if all(
            path in allowed and not path.is_symlink() and path.is_file()
            for path in files
        ):
            return files
    raise ValueError(
        f"{BACKUP} にインストーラーのものと確認できないファイルがあります。"
        "内容を確認し、必要なものを別の場所に移してから再実行してください"
    )


def discard(root):
    files = backup_files(root)
    # 記録を先に消して完了した更新を戻さないようにし、所有者の印は最後に消す。
    order = {root / JOURNAL: 0, root / OWNER: 2}
    for path in sorted(files, key=lambda path: order.get(path, 1)):
        path.unlink()
    if (root / BACKUP).exists():
        (root / BACKUP).rmdir()


def valid_record(record):
    """復旧で変更できる対象を、配布対象とそのリンク・ディレクトリに限定する。"""
    allowed = {name for name, _ in files()} | {MANIFEST}
    for entry in record["files"]:
        if entry["name"] not in allowed:
            return False
        if entry["before"] is not None and not (
            re.fullmatch("[a-f0-9]{64}", entry["before"])
            and 0 <= entry["mode"] <= 0o777
        ):
            return False
    for name, target in record["links"].items():
        skill = Path(name).name
        if (
            skill.startswith(".")
            or name != f".claude/skills/{skill}"
            or target != f"../../.agents/skills/{skill}"
        ):
            return False
    parents = {
        str(folder)
        for name in (*allowed, *record["links"], JOURNAL)
        for folder in Path(name).parents
    }
    return set(record["folders"]) <= parents - {"."}


def read_journal(root):
    """中断した更新の記録を返す。既存のファイルを変更する前の中断なら None。"""
    backup_files(root)
    path = regular(root, JOURNAL)
    if not path.exists():
        return None
    record = json.loads(path.read_bytes())
    try:
        if valid_record(record):
            return record
    except (AttributeError, KeyError, TypeError):
        pass
    raise ValueError(
        f"復旧記録が不正か、配布対象と一致しません: {JOURNAL}。"
        "中断した更新と同じ配布元で再実行してください"
    )


def restore(root, record):
    """退避した内容に戻す。途中で止まっても同じ記録から再実行できる。"""
    backup = root / BACKUP
    edited = []
    if (root / JOURNAL).exists():
        for index, entry in enumerate(record["files"]):
            path = regular(root, entry["name"])
            current = digest(path.read_bytes()) if path.exists() else None
            if current not in (None, entry["before"], entry["after"]):
                edited.append(entry["name"])
            saved = backup / str(index)
            # 退避がなければ、前回の復旧で既に戻したファイルとみなす。
            content = digest(saved.read_bytes()) if saved.exists() else current
            if entry["before"] and content != entry["before"]:
                raise ValueError(f"退避した内容が不正です: {BACKUP}/{index}")
        if edited:
            raise ValueError(
                "更新の中断後に変更されたファイルがあるため、復旧を中止します。"
                f"変更を別の場所に保全し、{BACKUP} と比べて戻してください: "
                + ", ".join(edited)
            )
        for index, entry in enumerate(record["files"]):
            path = root / entry["name"]
            saved = backup / str(index)
            if not entry["before"]:
                path.unlink(missing_ok=True)
            elif saved.exists():
                # 空き容量がなくても戻せるように、複製せず移動する。
                path.parent.mkdir(parents=True, exist_ok=True)
                saved.chmod(entry["mode"])
                saved.replace(path)
        for name, target in record["links"].items():
            link = directory(root, Path(name).parent) / Path(name).name
            if link.is_symlink() and os.readlink(link) == target:
                link.unlink()
    discard(root)
    for name in record["folders"]:
        try:
            (root / name).rmdir()
        except OSError:
            # 利用者のファイルが入ったディレクトリは残す。
            continue


def run(root, args):
    interrupted = read_journal(root)
    if interrupted:
        print("中断した更新があります。更新前の状態に戻してから続けます。")
        if args.dry_run:
            for entry in interrupted["files"]:
                print(f"RESTORE {entry['name']}")
            print("以降の変更予定は、復旧後の内容から決まります。")
            return
        restore(root, interrupted)
    changes, links = plan(root, args.update)
    for path, (data, _) in changes.items():
        action = "ADD"
        if path.exists():
            action = "MODE" if path.read_bytes() == data else "UPDATE"
        print(f"{action:6} {path.relative_to(root)}")
    if args.dry_run:
        apply_links(root, links, True)
    else:
        discard(root)
        if changes or links:
            apply(root, changes, links)
    if not changes and not links:
        print("変更なし")


def main():
    parser = argparse.ArgumentParser(
        description="プロジェクトのルートにハーネスを配置する。", allow_abbrev=False
    )
    parser.add_argument(
        "--target", type=Path, default=Path.cwd(), help="導入先（既定は現在地）"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="書き込まず変更予定を表示する"
    )
    parser.add_argument(
        "--update", action="store_true", help="導入済みの共通部分を更新する"
    )
    args = parser.parse_args()
    root = args.target.resolve()
    try:
        if root == SOURCE or SOURCE in root.parents or root == root.parent:
            raise ValueError("配布元の外にあるプロジェクトを指定してください")
        with exclusive(root, args.dry_run):
            run(root, args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "中断しました。同じコマンドで再実行できます。\n")


if __name__ == "__main__":
    main()
