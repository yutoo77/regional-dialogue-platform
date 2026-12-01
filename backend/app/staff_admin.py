"""Local bootstrap for the first administrator of a facility."""
from __future__ import annotations

from argparse import ArgumentParser
from getpass import getpass
import os
import re

from pydantic import ValidationError

from .pg_store import PostgresStore
from .service import ServiceError
from .staff_accounts import StaffAccounts, StaffCreate


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["bootstrap"])
    parser.add_argument("--facility-id", required=True)
    parser.add_argument("--facility-name", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--display-name", required=True)
    args = parser.parse_args()

    dsn = os.environ.get("RDP_DATABASE_URL")
    if not dsn:
        parser.error("RDP_DATABASE_URLを環境変数に指定してください。")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.facility_id):
        parser.error("施設IDは英数字・ハイフン・アンダースコアで指定してください。")
    facility_name = args.facility_name.strip()
    if not 1 <= len(facility_name) <= 160:
        parser.error("施設名を1〜160文字で指定してください。")
    password = getpass("初期管理者のパスワード（12文字以上）: ")
    if password != getpass("パスワード（確認）: "):
        parser.error("パスワードが一致しません。")
    try:
        payload = StaffCreate(username=args.username, display_name=args.display_name,
                              password=password, role="admin")
    except ValidationError:
        parser.error("ログイン名、表示名またはパスワードの条件を確認してください。")
    finally:
        del password

    from psycopg import Error

    try:
        store = PostgresStore(dsn)
        try:
            StaffAccounts(store).bootstrap(args.facility_id, facility_name, payload)
        finally:
            store.close()
    except ServiceError as error:
        parser.error(error.detail)
    except Error:
        parser.error("PostgreSQLに接続または初期登録できませんでした。環境変数とDBの状態を確認してください。")
    print("初期管理者を登録しました。職員画面からログインしてください。")


if __name__ == "__main__":
    main()
