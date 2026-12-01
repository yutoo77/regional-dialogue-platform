"""Run the PostgreSQL workspace in loopback-only demo mode."""
from argparse import ArgumentParser
import os
from pathlib import Path
import sys

import uvicorn
from fastapi.responses import FileResponse


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8025)
    parser.add_argument("--model", type=Path, help="Authorized local VRM to display in the visitor preview")
    args = parser.parse_args()
    if not os.environ.get("RDP_DATABASE_URL"):
        parser.error("Set RDP_DATABASE_URL to the dedicated PostgreSQL development database.")
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535.")
    model = args.model.resolve() if args.model else None
    if model and (model.suffix.lower() != ".vrm" or not model.is_file() or model.stat().st_size > 50 * 1024**2):
        parser.error("Choose an existing VRM file of at most 50 MiB.")
    root = Path(__file__).resolve().parents[1]
    if not (root / "frontend" / "dist" / "index.html").is_file():
        parser.error("Build the frontend with npm --prefix frontend run build.")
    os.environ.update(AI_MODE="demo", AI_GENERATION_ENABLED="true", AI_ENRICHMENT_ENABLED="false",
                      OPENAI_API_KEY="", LLM_API_KEY="", RDP_PUBLIC_ORIGIN="")
    sys.path.insert(0, str(root))
    from backend.app.main import app

    if model:
        @app.get("/api/visitor-preview/avatar", include_in_schema=False)
        def local_avatar():
            return FileResponse(model, media_type="model/gltf-binary", headers={"Cache-Control": "no-store"})

        # Place the optional, local-only route above the SPA catch-all.
        app.router.routes.insert(0, app.router.routes.pop())
    print(f"職員画面 http://127.0.0.1:{args.port}/admin", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
