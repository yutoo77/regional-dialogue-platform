"""Start the loopback-only, synthetic visitor preview with an existing local VRM."""
from argparse import ArgumentParser
from contextlib import asynccontextmanager
from pathlib import Path
import os
import sys

import httpx
import uvicorn
from fastapi.responses import FileResponse

ROOT = Path(__file__).resolve().parents[1]
MAX_MODEL_BYTES = 50 * 1024 * 1024


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, required=True, help='Local VRM you are authorized to use')
    parser.add_argument('--stt-model', type=Path, help='Existing local faster-whisper model directory')
    parser.add_argument('--stt-python', type=Path, help='Python executable with faster-whisper installed')
    parser.add_argument('--port', type=int, default=8016)
    args = parser.parse_args()
    model = args.model.resolve()
    if model.suffix.lower() != '.vrm' or not model.is_file() or model.stat().st_size > MAX_MODEL_BYTES:
        parser.error('--model must be an existing .vrm file no larger than 50 MiB')
    if args.stt_model and not (args.stt_model / 'model.bin').is_file():
        parser.error('--stt-model must point to an existing faster-whisper model')
    if args.stt_python and not args.stt_python.is_file():
        parser.error('--stt-python must point to an existing Python executable')
    if not 1024 <= args.port <= 65535:
        parser.error('--port must be between 1024 and 65535')

    work = ROOT / '.local' / 'shizuku-stage-preview'
    work.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        AI_MODE='demo',
        AI_GENERATION_ENABLED='true',
        AI_ENRICHMENT_ENABLED='false',
        DATABASE_PATH=str(work / 'fictional.sqlite3'),
        OPENAI_API_KEY='',
        LLM_API_KEY='',
        STT_MODEL_PATH=str(args.stt_model.resolve()) if args.stt_model else '',
        STT_PYTHON_PATH=str(args.stt_python.resolve()) if args.stt_python else '',
        VOICEVOX_BASE_URL='http://127.0.0.1:50021',
    )
    # The legacy preview seeds its own SQLite and cannot attach to a staff database.
    os.environ['RDP_DATABASE_URL'] = ''

    sys.path.insert(0, str(ROOT))
    from backend.app.main import app

    @app.get('/api/visitor-preview/avatar', include_in_schema=False)
    def local_avatar():
        return FileResponse(model, media_type='model/gltf-binary', headers={'Cache-Control': 'no-store'})

    # The application ends its routing with a catch-all frontend path.
    app.router.routes.insert(0, app.router.routes.pop())
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def preview_lifespan(application):
        async with original_lifespan(application):
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1') as client:
                surveys = await client.get('/api/surveys')
                surveys.raise_for_status()
                survey = next((item for item in surveys.json() if item.get('active_schema_id')), None)
                if survey is None:
                    result = await client.post('/api/projects/start', json={
                        'title': 'みはらし案内所（架空）',
                        'purpose': '景色や案内について、来訪者が感じたことを聞く。',
                    })
                    result.raise_for_status()
                    survey = result.json()
                print(f"http://127.0.0.1:{args.port}/visit/{survey['id']}?preview=local", flush=True)
            yield

    app.router.lifespan_context = preview_lifespan
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning')


if __name__ == '__main__':
    main()
