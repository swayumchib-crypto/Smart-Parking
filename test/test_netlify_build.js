const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');

const root = path.resolve(__dirname, '..');
const output = path.join(root, 'dist', 'netlify');
const buildScript = path.join(root, 'scripts', 'build-netlify.js');

function runBuild(apiOrigin) {
    const env = { ...process.env };
    if (apiOrigin === undefined) {
        delete env.SMARTPARK_API_ORIGIN;
    } else {
        env.SMARTPARK_API_ORIGIN = apiOrigin;
    }
    return spawnSync(process.execPath, [buildScript], {
        cwd: root,
        env,
        encoding: 'utf8',
    });
}

test('Netlify build publishes only the public dashboard and routes', () => {
    try {
        const result = runBuild('https://smartpark-api.onrender.com');
        assert.equal(result.status, 0, result.stderr);

        for (const file of [
            'index.html',
            'css/style.css',
            'js/charts.js',
            'js/user-portal.js',
            '404.html',
            '_redirects',
        ]) {
            assert.equal(fs.existsSync(path.join(output, file)), true, `${file} should be published`);
        }
        assert.equal(fs.existsSync(path.join(output, 'admin.html')), false);
        assert.equal(fs.existsSync(path.join(output, 'js', 'admin.js')), false);
        assert.equal(fs.existsSync(path.join(output, 'server.py')), false);
        assert.equal(fs.existsSync(path.join(output, '.env')), false);
        assert.equal(fs.existsSync(path.join(output, 'data')), false);

        const redirects = fs.readFileSync(path.join(output, '_redirects'), 'utf8');
        assert.match(redirects, /^\/api\/admin\/\* \/404\.html 404!$/m);
        assert.match(redirects, /^\/api\/\* https:\/\/smartpark-api\.onrender\.com\/api\/:splat 200!$/m);
        assert.match(redirects, /^\/auth\/\* https:\/\/smartpark-api\.onrender\.com\/auth\/:splat 200!$/m);
    } finally {
        fs.rmSync(output, { recursive: true, force: true });
    }
});

test('Netlify build rejects missing or non-HTTPS API origins', () => {
    assert.notEqual(runBuild(undefined).status, 0);
    assert.notEqual(runBuild('http://smartpark-api.onrender.com').status, 0);
});
