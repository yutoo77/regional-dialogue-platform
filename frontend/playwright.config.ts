import { defineConfig } from '@playwright/test';
import { randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';
import path from 'node:path';

const projectRoot = path.resolve(import.meta.dirname, '..');
const python = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python';

export default defineConfig({
  testDir: './tests',
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [['list'], ['json', { outputFile: 'test-results/results.json' }]],
  use: {
    baseURL: 'http://127.0.0.1:8766',
    viewport: { width: 1440, height: 1000 },
    locale: 'ja-JP',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    channel: process.env.PLAYWRIGHT_CHANNEL || (process.platform === 'win32' ? 'msedge' : undefined),
  },
  webServer: {
    command: `"${path.resolve(projectRoot, python)}" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8766 --timeout-keep-alive 30`,
    cwd: projectRoot,
    url: 'http://127.0.0.1:8766/api/health',
    reuseExistingServer: false,
    env: {
      RDP_DATABASE_URL: '',
      OPENAI_API_KEY: '',
      LLM_API_KEY: '',
      AI_MODE: 'demo',
      AI_GENERATION_ENABLED: 'true',
      AI_ENRICHMENT_ENABLED: 'false',
      DATABASE_PATH: path.join(tmpdir(), `regional-dialogue-e2e-${randomUUID()}.sqlite3`),
    },
    timeout: 30_000,
  },
});
