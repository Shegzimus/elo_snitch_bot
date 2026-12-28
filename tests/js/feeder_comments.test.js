const test = require('node:test');
const assert = require('node:assert');

const { FEEDER_COMMENTS, feederComment } = require('../../src/js/feeder_comments');

const groupOf = (kda) => FEEDER_COMMENTS.findIndex((group) => group.comments.includes(feederComment(kda, 0)));

test('a worse KDA gets a harsher group', () => {
    assert.deepStrictEqual([0, 0.19, 0.2, 0.36, 0.4, 0.5, 0.6, 0.79].map(groupOf), [0, 0, 1, 1, 2, 2, 3, 3]);
});

test('raising MAX_KDA in the pipeline still finds a comment', () => {
    assert.strictEqual(groupOf(1.4), FEEDER_COMMENTS.length - 1);
});

test('no joke repeats within a message of five players', () => {
    for (const { below, comments } of FEEDER_COMMENTS) {
        const kda = below === Infinity ? 0.7 : below - 0.01;
        const jokes = [100, 101, 102, 103, 104].map((turn) => feederComment(kda, turn));
        assert.strictEqual(new Set(jokes).size, Math.min(5, comments.length), `group below ${below}`);
    }
});

test('the groups are in ascending order and every comment has text', () => {
    const limits = FEEDER_COMMENTS.map((group) => group.below);
    assert.deepStrictEqual(limits, [...limits].sort((a, b) => a - b));
    for (const { comments } of FEEDER_COMMENTS) {
        assert.ok(comments.every((comment) => typeof comment === 'string' && comment.trim()));
    }
});
