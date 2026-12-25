/**
 * Message text extraction and the reconnect policy.
 */

const test = require('node:test');
const assert = require('node:assert');

const { MAX_DELAY_MS, messageText, reconnectDelay } = require('../../src/js/whatsapp');

test('messageText reads plain, extended and disappearing messages', () => {
    assert.strictEqual(messageText({ message: { conversation: '!help' } }), '!help');
    assert.strictEqual(messageText({ message: { extendedTextMessage: { text: '!help' } } }), '!help');
    assert.strictEqual(
        messageText({ message: { ephemeralMessage: { message: { extendedTextMessage: { text: '!help' } } } } }),
        '!help',
    );
});

test('messageText is null when there is no text', () => {
    assert.strictEqual(messageText({ message: { imageMessage: { caption: '!help' } } }), null);
    assert.strictEqual(messageText({ message: null }), null);
    assert.strictEqual(messageText({}), null);
});

test('reconnectDelay gives up only when logged out', () => {
    assert.strictEqual(reconnectDelay(401, 1), null);
    [403, 408, 428, 500, 503, undefined].forEach((code) => assert.ok(reconnectDelay(code, 1) > 0));
});

test('reconnectDelay restarts at once after pairing', () => {
    assert.strictEqual(reconnectDelay(515, 1), 0);
});

test('reconnectDelay backs off and is capped', () => {
    assert.ok(reconnectDelay(428, 2) > reconnectDelay(428, 1));
    assert.strictEqual(reconnectDelay(428, 5000), MAX_DELAY_MS);
});

test('reconnectDelay does not fight another copy of the bot', () => {
    assert.strictEqual(reconnectDelay(440, 1), MAX_DELAY_MS);
});
