const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '..', 'js', 'user-portal.js'), 'utf8');
const context = vm.createContext({ document: { addEventListener() {} } });
vm.runInContext(`${source}\nglobalThis.formatApiError = formatApiError;`, context);

test('formats structured FastAPI validation errors as readable messages', () => {
    const message = context.formatApiError([
        { loc: ['body', 'username'], msg: 'String should match pattern' },
        { loc: ['body', 'email'], msg: 'Enter a valid email address.' },
    ], 422);

    assert.equal(
        message,
        'username: String should match pattern email: Enter a valid email address.',
    );
    assert.doesNotMatch(message, /\[object Object\]/);
});

test('keeps string API errors and uses a status fallback for unknown details', () => {
    assert.equal(context.formatApiError('Username or email is already registered.', 409),
        'Username or email is already registered.');
    assert.equal(context.formatApiError({ reason: 'unknown' }, 500), 'Request failed (500).');
});
