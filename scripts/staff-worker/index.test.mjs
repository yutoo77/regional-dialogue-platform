import assert from 'node:assert/strict';
import test from 'node:test';
import worker from './index.mjs';

const host = 'rdp-staff.example.workers.dev';
const address = 'https://' + host + '/api/auth/session';

test('configured host and Access assertion are required before contacting the service', async () => {
  let requests = 0;
  const env = { STAFF_HOST: host, RDP: { fetch: () => { requests++; return new Response(); } } };
  assert.equal((await worker.fetch(new Request(address), env)).status, 401);
  assert.equal((await worker.fetch(new Request('https://preview.example.test/'), env)).status, 404);
  assert.equal(requests, 0);
});

test('the fixed service receives the staff identity, its own cookie, the request origin and the original body', async () => {
  const headers = {
    'Cf-Access-Jwt-Assertion': 'unit-test-assertion', Cookie: 'CF_Authorization=gateway; rdp_staff=fixture',
    Origin: 'https://' + host, 'X-RDP-CSRF': 'fixture-csrf', 'Content-Type': 'application/json',
  };
  const env = { STAFF_HOST: host, RDP: { async fetch(url, init) {
    assert.equal(url, 'http://' + host + '/api/staff/accounts?test=1');
    assert.equal(init.method, 'PATCH');
    assert.equal(init.redirect, 'manual');
    assert.equal(init.headers.get('cookie'), 'rdp_staff=fixture');
    assert.equal(init.headers.get('origin'), headers.Origin);
    assert.equal(init.headers.get('x-rdp-csrf'), headers['X-RDP-CSRF']);
    assert.equal(init.headers.get('cf-access-jwt-assertion'), headers['Cf-Access-Jwt-Assertion']);
    assert.equal(await new Response(init.body).text(), '{"example":true}');
    return new Response(null, { status: 204, headers: { 'set-cookie': 'rdp_staff=fixture; Secure; HttpOnly' } });
  } } };
  const result = await worker.fetch(new Request('https://' + host + '/api/staff/accounts?test=1', {
    method: 'PATCH', headers, body: '{"example":true}',
  }), env);
  assert.equal(result.status, 204);
  assert.match(result.headers.get('set-cookie'), /Secure; HttpOnly/);
});

test('an offline home PC returns an uncached service-unavailable response', async () => {
  const env = { STAFF_HOST: host, RDP: { fetch: () => Promise.reject(new Error()) } };
  const result = await worker.fetch(new Request(address, { headers: { 'cf-access-jwt-assertion': 'fixture' } }), env);
  assert.equal(result.status, 503);
  assert.equal(result.headers.get('cache-control'), 'no-store');
});
