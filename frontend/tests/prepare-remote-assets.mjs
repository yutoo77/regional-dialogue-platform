import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { syntheticVRM } from './support/syntheticVRM.ts';

const directory = fileURLToPath(new URL('../../.local/rdp-remote/guide-assets/', import.meta.url));
await mkdir(directory, { recursive: true });
const bytes = syntheticVRM({ name: 'RDPの架空テスト形状' });
const sha256 = createHash('sha256').update(bytes).digest('hex');
const catalog = { assets: [{
  id: 'coastal-sample', label: '架空テスト形状', sha256, facility_ids: ['mihara-park'],
}] };
for (const [name, expected] of [['coastal-sample.vrm', bytes], ['manifest.json', Buffer.from(JSON.stringify(catalog, null, 2))]]) {
  const target = path.join(directory, name);
  try {
    await writeFile(target, expected, { flag: 'wx' });
  } catch (error) {
    if (error.code !== 'EEXIST') throw error;
    assert.ok((await readFile(target)).equals(expected), 'Rehearsal asset differs from the original fixture: ' + name);
  }
}
console.log('Prepared one synthetic, facility-scoped rehearsal VRM.');
