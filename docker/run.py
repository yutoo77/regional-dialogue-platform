"""Pass the Compose database credential to the app without putting it in argv."""
from pathlib import Path
import os
import sys
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from psycopg.conninfo import make_conninfo


def main():
    if sys.argv[1:] == ["--health"]:
        origin = urlsplit(os.getenv("RDP_PUBLIC_ORIGIN", "http://127.0.0.1:8000"))
        request = Request("http://127.0.0.1:8000/api/health",
                          headers={"Host": origin.netloc, "X-Forwarded-Proto": origin.scheme})
        try:
            with urlopen(request, timeout=5):
                return
        except (OSError, URLError):
            raise SystemExit(1) from None
    try:
        password = Path("/run/secrets/db_password").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise SystemExit("Composeのアプリ用DB秘密ファイルを読み込めません。") from None
    if not password or "\x00" in password or not sys.argv[1:]:
        raise SystemExit("Composeのアプリ用DB秘密ファイルまたは実行コマンドが無効です。")
    os.environ["RDP_DATABASE_URL"] = make_conninfo(host="db", port=5432, dbname="rdp", user="rdp", password=password)
    if os.getenv("AI_MODE") == "llm" and os.getenv("AI_GENERATION_ENABLED", "false").lower() == "true":
        path = Path(os.getenv("LLM_USAGE_PATH", "")).resolve()
        if (not path.is_relative_to("/var/lib/rdp/usage") or not path.is_file()
                or not all(os.getenv(key) for key in ("LLM_REQUEST_LIMIT", "LLM_BUDGET_USD"))):
            raise SystemExit("実LLM生成には既存の利用台帳・承認済み回数・費用上限が必要です。")
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
