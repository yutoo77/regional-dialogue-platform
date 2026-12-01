// Cloudflare Access authenticates the browser before this Worker runs.
// The RDP origin independently verifies the signed assertion on every request.
const forwardedHeaders = [
  'accept', 'accept-language', 'content-type', 'origin', 'range',
  'if-none-match', 'if-modified-since', 'x-rdp-csrf', 'cf-access-jwt-assertion',
];

function unavailable(status) {
  return new Response(null, { status, headers: { 'Cache-Control': 'no-store', 'X-RDP-Check': 'access' } });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.protocol !== 'https:' || url.host !== env.STAFF_HOST || !env.RDP) return unavailable(404);
    if (!request.headers.get('cf-access-jwt-assertion')) return unavailable(401);

    const headers = new Headers();
    for (const name of forwardedHeaders) {
      const value = request.headers.get(name);
      if (value !== null) headers.set(name, value);
    }
    const staffCookies = (request.headers.get('cookie') || '').split(';')
      .map(value => value.trim()).filter(value => value.startsWith('rdp_staff='));
    if (staffCookies.length > 1) return unavailable(400);
    if (staffCookies.length) headers.set('cookie', staffCookies[0]);

    // The service binding fixes the transport destination to the private
    // tunnel's single loopback port. The URL supplies the registered Host.
    url.protocol = 'http:';
    try {
      return await env.RDP.fetch(url.toString(), {
        method: request.method,
        headers,
        body: request.body,
        redirect: 'manual',
      });
    } catch {
      return unavailable(503);
    }
  },
};
