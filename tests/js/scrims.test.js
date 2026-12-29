/** Scrims: recognising an uploaded replay, handing it to Python, and the messages. */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { Readable } = require('stream');

const { runCommand } = require('../../src/js/commands');
const { createQueue, importReplay } = require('../../src/js/replays');
const { formatImport, formatReceived, formatScoreboard, formatScrims, formatScrimStats } = require('../../src/js/scrim_format');
const { replayDocument } = require('../../src/js/whatsapp');

const STAMP = '2026-08-08_21-32-50';
const NOW = new Date(2026, 7, 8, 21, 32, 50);

const row = (name, team, extra = {}) => ({
    name, team, won: team === 'red', champion: 'Lux', kills: 4, deaths: 4, assists: 4, kda: 2,
    damage: 20000, damage_share: 0.2, seconds_dead: 100, ...extra,
});
const carry = row('Carry', 'blue', { damage: 66075, damage_share: 0.41 });
const best = row('Best', 'red', { kda: 5 });
const feeder = row('Feeder', 'blue', { kda: 0.55, deaths: 11, seconds_dead: 420 });
const scrim = {
    match_id: 'EUW1_8089499538', minutes: 34, winner: 'red',
    teams: {
        red: { kills: 42, gold: 73185, towers: 10, dragons: 4, barons: 1 },
        blue: { kills: 32, gold: 69543, towers: 2, dragons: 1, barons: 0 },
    },
    players: [carry, best, feeder], best, feeder,
};
const data = {
    timestamp: STAMP, total: 7, recent: [scrim],
    players: [{
        name: 'Carry', games: 3, wins: 2, losses: 1, win_rate: 67, kda: 2.88, damage_share: 0.41,
        cs_per_minute: 8.1, champions: [{ name: 'Sivir', games: 2 }, { name: 'Zeri', games: 1 }],
    }],
};

test('replayDocument finds replays, also with a caption or disappearing messages', () => {
    const documentMessage = { fileName: 'EUW1-1.ROFL', fileLength: '20017690' };
    const wrapped = { documentWithCaptionMessage: { message: { documentMessage } } };
    for (const message of [{ documentMessage }, wrapped, { ephemeralMessage: { message: wrapped } }]) {
        assert.deepStrictEqual(replayDocument({ message }), { fileName: 'EUW1-1.ROFL', size: 20017690 });
    }
    assert.strictEqual(replayDocument({ message: { documentMessage: { fileName: 'cv.pdf' } } }), null);
    assert.strictEqual(replayDocument({ message: { conversation: 'x.rofl' } }), null);
    assert.strictEqual(replayDocument({}), null);
});

test('formatScoreboard puts the winner first and names the highlights', () => {
    const message = formatScoreboard(scrim);
    assert.match(message, /^\*SCRIM RESULT\* - 34 min\n\*RED WINS\* - Kills 42 : 32 \| Gold 73\.2k : 69\.5k\nTowers 10 : 2 \| Dragons 4 : 1 \| Barons 1 : 0\n\n\*RED\*\nBest \(Lux\) 4\/4\/4 - 20% damage\n\n\*BLUE\*/);
    assert.match(message, /\*Most damage:\* Carry, 66\.1k and still lost\n\*Most time dead:\* Feeder, 7 min 0 s\n\*Feeder:\* Feeder, 0\.55 KDA - _.+_\n$/);
    assert.strictEqual(formatScoreboard(scrim), message);
    assert.doesNotMatch(formatScoreboard({ ...scrim, feeder: null }), /\*Feeder:/);
    assert.doesNotMatch(formatScoreboard({ ...scrim, players: [], best: null, feeder: null }), /undefined|Best KDA/);
});

test('formatReceived says how many replays are ahead', () => {
    assert.match(formatReceived(0), /received\. Processing it now/);
    assert.match(formatReceived(1), /after 1 other replay\./);
    assert.match(formatReceived(4), /after 4 other replays\./);
});

test('formatImport explains duplicates and refusals', () => {
    assert.match(formatImport({ status: 'saved', scrim }), /SCRIM RESULT/);
    assert.match(formatImport({ status: 'duplicate', match_id: 'EUW1_1' }), /already saved \(EUW1_1\).*not counted again/);
    assert.strictEqual(formatImport({ status: 'rejected', reason: 'Because.' }), 'Because.');
});

test('!scrims and !scrimstats share one snapshot', async () => {
    const requested = [];
    const read = async (folder) => { requested.push(folder); return data; };
    assert.match(await runCommand('!scrims', { read, now: NOW }),
        /^\*RECENT SCRIMS\* \(7 saved\)\n\n\*1\. RED won 42-32\* \(34 min\)\nWon: Best\nLost: Carry, Feeder\nBest KDA: Best \(Lux\) 4\/4\/4\n/);
    assert.match(await runCommand('!scrimstats', { read, now: NOW }),
        /^\*SCRIM STATS\* \(7 scrims\)\n\n1\. \*Carry\* - 2W-1L \(67%\)\n2\.88 KDA, 41% damage, 8\.1 CS\/min\n\n_Last updated/);
    assert.deepStrictEqual(requested, ['scrims', 'scrims']);
});

test('without scrims both commands say how to add one', () => {
    const empty = { timestamp: STAMP, total: 0, recent: [], players: [] };
    assert.match(formatScrims(empty, NOW), /No scrims yet\. Send a \.rofl/);
    assert.match(formatScrimStats(empty, NOW), /No scrims yet\. Send a \.rofl/);
});

const leftovers = () => fs.readdirSync(os.tmpdir()).filter((name) => name.startsWith('replay-')).length;

test('importReplay hands over the file and name, then deletes the file', async () => {
    const before = leftovers();
    const script = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'fake-')), 'fake.js');
    fs.writeFileSync(script, `const [file, name] = process.argv.slice(2);
        console.error('a log line');
        console.log(JSON.stringify({ name, bytes: require('fs').statSync(file).size }));`);
    const name = 'EUW1-1; rm -rf $(x).rofl';
    const options = { python: process.execPath, script };
    assert.deepStrictEqual(
        await importReplay(Readable.from([Buffer.alloc(300), Buffer.alloc(200)]), name, options), { name, bytes: 500 });
    await assert.rejects(importReplay(Readable.from([Buffer.alloc(500)]), name, { ...options, max: 400 }), /larger than/);
    assert.strictEqual(leftovers(), before);
    fs.rmSync(path.dirname(script), { recursive: true });
});

test('the queue runs one task at a time, survives a failure and refuses overflow', async () => {
    const queue = createQueue(2);
    const events = [];
    const task = (name, fail) => async () => {
        events.push(`${name} start`);
        await new Promise((resolve) => { setTimeout(resolve, 5); });
        events.push(`${name} end`);
        if (fail) throw new Error('no');
    };
    const first = queue.add(task('a', true));
    const second = queue.add(task('b'));
    assert.strictEqual(queue.length, 2);
    assert.strictEqual(queue.add(task('c')), null);
    await assert.rejects(first);
    await second;
    assert.deepStrictEqual(events, ['a start', 'a end', 'b start', 'b end']);
    await queue.add(task('d'));
    assert.strictEqual(events.at(-1), 'd end');
    assert.strictEqual(queue.length, 0);
});
