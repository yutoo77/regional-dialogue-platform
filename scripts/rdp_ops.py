"""Back up PostgreSQL or rehearse an RDP restore in a separate database."""
from __future__ import annotations

from argparse import ArgumentParser, ArgumentTypeError
from contextlib import contextmanager
from hashlib import file_digest
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SESSION_TABLES = ("staff_sessions", "visitor_sessions", "staff_login_attempts")
COMPOSE_DATABASE_ENV = """
PGUSER="${POSTGRES_USER:-postgres}"
PGHOST=/var/run/postgresql
PGPORT=5432
PGCONNECT_TIMEOUT=5
PGAPPNAME=rdp-ops
PGPASSWORD="$(cat "${POSTGRES_PASSWORD_FILE:?}")"
export PGUSER PGHOST PGPORT PGCONNECT_TIMEOUT PGAPPNAME PGPASSWORD
exec "$@"
"""
STATUS_SQL = """
SELECT current_database();
SELECT 'facilities', count(*) FROM public.facilities
UNION ALL SELECT 'surveys', count(*) FROM public.surveys
UNION ALL SELECT 'conversations', count(*) FROM public.conversations
UNION ALL SELECT 'messages', count(*) FROM public.conversation_messages
UNION ALL SELECT 'opinions', count(*) FROM public.candidates
UNION ALL SELECT 'embeddings', count(*) FROM public.knowledge_passage_embeddings;
SELECT 'jobs ' || task || ' ' || state, count(*)
FROM public.jobs GROUP BY task, state ORDER BY task, state;
SELECT 'idle conversation', count(*) FROM public.conversations WHERE body ? 'ended_due_to_inactivity_at';
"""


def database_name(value):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value):
        raise ArgumentTypeError("DB名は英小文字で始まる63文字以内の英数字・アンダースコアを使用してください。")
    return value


@contextmanager
def new_private_file(path):
    # 0600 on Unix. On Windows the backup directory's inherited ACL applies.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    complete = False
    try:
        with os.fdopen(fd, "wb") as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        complete = True
    finally:
        if not complete:
            path.unlink(missing_ok=True)


def pg(args, tool, *options, input_file=None, output_file=None):
    if args.native_bin:
        command = [str(args.native_bin.resolve() / tool), *options]
    else:
        project = ["--project-name", args.project] if args.project else []
        command = [
            "docker", "compose", *project, "exec", "-T", "db",
            "sh", "-ceu", COMPOSE_DATABASE_ENV, "rdp-ops", tool, *options,
        ]
    env = {**os.environ, "PGCONNECT_TIMEOUT": "5", "PGAPPNAME": "rdp-ops"}
    try:
        result = subprocess.run(
            command, cwd=ROOT, stdin=input_file if input_file is not None else subprocess.DEVNULL,
            stdout=output_file if output_file is not None else subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"{tool}を起動できません。PostgreSQLのクライアントまたはComposeを確認してください。") from exc
    if result.returncode:
        raise RuntimeError(f"{tool}が終了コード{result.returncode}で失敗しました。接続・権限・対象の状態を確認してください。")
    return result.stdout


def checksum_path(archive):
    return archive.with_name(archive.name + ".sha256")


def inspect_archive(args, archive):
    pg(args, "pg_restore", "--list", input_file=archive)
    archive.seek(0)


def backup(args):
    with new_private_file(checksum_path(args.archive)) as checksum:
        with new_private_file(args.archive) as archive:
            pg(args, "pg_dump", "--format=custom", "--no-password", "--lock-wait-timeout=5s",
               "--no-privileges", *(f"--exclude-table-data=public.{table}" for table in SESSION_TABLES),
               f"--dbname={args.database}", output_file=archive)
            with args.archive.open("rb") as saved:
                inspect_archive(args, saved)
                checksum.write(file_digest(saved, "sha256").hexdigest().encode("ascii") + b"\n")
    print("バックアップとSHA-256を保存しました。")


def sql(args, database, statement):
    return pg(
        args, "psql", "--no-psqlrc", "--no-password", "--quiet", "--tuples-only", "--no-align",
        "--set=ON_ERROR_STOP=1", f"--dbname={database}", "--command", statement,
    )


def status(args):
    output = sql(args, args.database, STATUS_SQL)
    print(output.decode("ascii").strip())


def restore(args):
    if not re.fullmatch(r"rdp_restore_[a-z0-9][a-z0-9_]*", args.database):
        raise RuntimeError("復元先には新規の rdp_restore_ で始まるDB名を指定してください。")
    if args.native_bin:
        if not os.environ.get("PGHOST", "").startswith("/") or "," in os.environ["PGHOST"]:
            raise RuntimeError("ネイティブ復元には隔離したPostgreSQLのUnixソケットをPGHOSTに指定してください。")
    elif not args.project or not re.fullmatch(r"rdp-restore-[a-z0-9][a-z0-9-]*", args.project):
        raise RuntimeError("復元には隔離した rdp-restore- で始まるComposeプロジェクトを明示してください。")

    with checksum_path(args.archive).open("rb") as checksum, args.archive.open("rb") as archive:
        if checksum.read(66) != file_digest(archive, "sha256").hexdigest().encode("ascii") + b"\n":
            raise RuntimeError("バックアップのSHA-256が一致しません。")
        archive.seek(0)
        inspect_archive(args, archive)
        owner = [] if args.native_bin else ["--owner=rdp"]
        role = [] if args.native_bin else ["--role=rdp"]
        pg(args, "createdb", "--no-password", "--maintenance-db=postgres", "--template=template0",
           *owner, "--", args.database)
        sql(args, "postgres", f'REVOKE CONNECT ON DATABASE "{args.database}" FROM PUBLIC')
        pg(args, "pg_restore", "--no-password", "--single-transaction", "--no-owner", "--no-privileges",
           *role, f"--dbname={args.database}", input_file=archive)
    # Older archives can contain still-valid tokens. Restore targets are newly
    # created and isolated, so invalidate their private session state before use.
    sql(args, args.database, "TRUNCATE " + ", ".join(f"public.{table}" for table in SESSION_TABLES))
    status(args)


def main():
    parser = ArgumentParser(description=__doc__)
    connection = parser.add_mutually_exclusive_group()
    connection.add_argument("--project", help="Compose project (required for restore)")
    connection.add_argument("--native-bin", type=Path, help="PostgreSQL bin directory; connect via libpq settings")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("backup", "restore", "status"):
        action = actions.add_parser(name)
        action.add_argument("--database", type=database_name, required=True)
        if name != "status":
            action.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()

    try:
        {"backup": backup, "restore": restore, "status": status}[args.action](args)
    except OSError:
        print("バックアップファイル・親フォルダー・既存ファイルを確認してください。", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
