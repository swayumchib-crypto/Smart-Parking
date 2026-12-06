const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const output = path.join(root, 'dist', 'netlify');
const configuredOrigin = process.env.SMARTPARK_API_ORIGIN;

if (!configuredOrigin) {
    throw new Error('Set SMARTPARK_API_ORIGIN to the HTTPS URL of the Render service.');
}

let apiOrigin;
try {
    const parsedOrigin = new URL(configuredOrigin);
    if (parsedOrigin.protocol !== 'https:' || parsedOrigin.pathname !== '/' ||
        parsedOrigin.search || parsedOrigin.hash || parsedOrigin.username || parsedOrigin.password) {
        throw new Error();
    }
    apiOrigin = parsedOrigin.origin;
} catch {
    throw new Error('SMARTPARK_API_ORIGIN must be an HTTPS origin without a path or credentials.');
}

fs.rmSync(output, { recursive: true, force: true });

for (const file of [
    'index.html',
    'css/style.css',
    'js/charts.js',
    'js/user-portal.js',
]) {
    const destination = path.join(output, file);
    fs.mkdirSync(path.dirname(destination), { recursive: true });
    fs.copyFileSync(path.join(root, file), destination);
}

fs.writeFileSync(
    path.join(output, '404.html'),
    '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Not found · SmartPark</title><body><main><h1>Page not found</h1><p><a href="/">Return to SmartPark parking</a></p></main></body></html>\n',
);

fs.writeFileSync(
    path.join(output, '_redirects'),
    [
        '/admin /404.html 404!',
        '/admin/* /404.html 404!',
        '/admin.html /404.html 404!',
        '/api/admin/* /404.html 404!',
        `/api/* ${apiOrigin}/api/:splat 200!`,
        `/auth/* ${apiOrigin}/auth/:splat 200!`,
        '',
    ].join('\n'),
);

console.log(`Built public SmartPark dashboard for ${apiOrigin}; admin files were not published.`);
