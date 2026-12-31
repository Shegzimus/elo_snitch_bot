/** Scrims: recognising an uploaded replay, handing it to Python, and the messages. */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { Readable } = require('stream');

const { runCommand } = require('../../src/js/commands');
const { createQueue, importReplay } = require('../../src/js/replays');
const {
    formatImport, formatLink, formatLobby, formatRegister, formatOwnScrimStats, formatReceived, formatScoreboard, formatScrims, formatScrimStats,
} = require('../../src/js/scrim_format');
const { mentions, replayDocument, senderId } = require('../../src/js/whatsapp');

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
        puuid: 'id-carry', name: 'Carry', since: '2026/08/01', games: 3, wins: 2, losses: 1, win_rate: 67, kda: 2.88, damage_share: 0.41,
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

test('grades appear once a snapshot has them', () => {
    const player = { ...data.players[0], grade: 'A' };
    assert.match(formatScoreboard({ ...scrim, players: [{ ...best, grade: 'S+' }] }), /Best \(Lux\) 4\/4\/4 - 20% damage - \*S\+\*\n/);
    assert.match(formatScrimStats({ ...data, players: [player] }, NOW), /2W-1L \(67%\) - \*A\*\n2\.88 KDA/);
    const links = { '1@lid': { name: 'Carry', puuid: 'id-carry' } };
    assert.match(formatOwnScrimStats({ ...data, links, players: [player] }, NOW, '1@lid'),
        /\(67%\)\n\*Average grade:\* A\n\*KDA:\* 2\.88/);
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

test('!scrims and !scrimstats all share one snapshot', async () => {
    const requested = [];
    const read = async (folder) => { requested.push(folder); return data; };
    assert.match(await runCommand('!scrims', { read, now: NOW }),
        /^\*RECENT SCRIMS\* \(7 saved\)\n\n\*1\. RED won 42-32\* \(34 min\)\nWon: Best\nLost: Carry, Feeder\nBest KDA: Best \(Lux\) 4\/4\/4\n/);
    assert.match(await runCommand('!scrimstats all', { read, now: NOW }),
        /^\*SCRIM STATS\* \(7 scrims\)\n\n1\. \*Carry\* - 2W-1L \(67%\)\n2\.88 KDA, 41% damage, 8\.1 CS\/min\n\n_Last updated/);
    assert.deepStrictEqual(requested, ['scrims', 'scrims']);
});

test('without scrims both commands say how to add one', () => {
    const empty = { timestamp: STAMP, total: 0, recent: [], players: [] };
    assert.match(formatScrims(empty, NOW), /No scrims yet\. Send a \.rofl/);
    assert.match(formatScrimStats(empty, NOW), /No scrims yet\. Send a \.rofl/);
});

// A private folder, so a second test run cannot disturb the count.
process.env.TMPDIR = fs.mkdtempSync(path.join(os.tmpdir(), 'scrims-test-'));
test.after(() => fs.rmSync(process.env.TMPDIR, { recursive: true, force: true }));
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

test('!scrimstats answers whoever asked', async () => {
    const links = { '1@lid': { name: 'Old name', puuid: 'id-carry' }, '2@lid': { name: 'Newcomer', puuid: null } };
    const ask = (sender) => runCommand('!scrimstats', { read: async () => ({ ...data, links }), now: NOW, sender });
    assert.match(await ask('1@lid'),
        /^\*CARRY IN SCRIMS SINCE 2026\/08\/01\*\n\n\*Record:\* 2W-1L \(67%\)\n\*KDA:\* 2\.88\n\*Damage:\* 41% of the team\n\*CS:\* 8\.1 per minute\n\n_Last updated/);
    assert.strictEqual(await ask('2@lid'), 'No scrims saved for Newcomer yet.');
    assert.strictEqual(formatOwnScrimStats({ ...data, links, first_upload: '2026-08-01' }, NOW, '2@lid'),
        "You haven't played in any scrims since 2026-08-01.");
    for (const stranger of ['3@lid', null]) {
        assert.match(await ask(stranger), /don't know your League account yet\.\nSend !link followed by your Riot ID/);
    }
    assert.match(formatOwnScrimStats(data, NOW, '1@lid'), /don't know/); // A snapshot from before links.
});

test('formatLink confirms, or passes on the reason', () => {
    assert.match(formatLink({ status: 'linked', name: 'A#EUW' }), /now linked to A#EUW/);
    assert.match(formatLink({ status: 'unlinked', name: 'A#EUW' }), /A#EUW is no longer linked/);
    assert.strictEqual(formatLink({ status: 'rejected', reason: 'Because.' }), 'Because.');
});

test('senderId is the same on every device and never a phone number', () => {
    const from = (key) => senderId({ key }, '9:3@lid');
    assert.strictEqual(from({ participant: '1:60@lid' }), '1@lid');
    assert.strictEqual(from({ participant: '1@lid' }), '1@lid');
    assert.strictEqual(from({ participant: '49123@s.whatsapp.net', participantAlt: '1@lid' }), '1@lid');
    assert.strictEqual(from({ fromMe: true, participant: '49123@s.whatsapp.net' }), '9@lid');
    assert.strictEqual(from({ participant: '49123@s.whatsapp.net' }), null);
    assert.strictEqual(senderId({ key: { fromMe: true } }, undefined), null);
});

test('!scrims <role> puts the opponents in brackets', async () => {
    const top = [{ name: 'A', wins: 2, losses: 1, win_rate: 67, stats: [
        { label: 'Turret damage', value: '7.0k', opponents: '2.0k' }, { label: 'CS/min', value: '8.6', opponents: null }] }];
    const ask = (name, roles) => runCommand(name, { read: async () => ({ ...data, roles, min_role_games: 3 }), now: NOW });
    assert.match(await ask('!scrims top', { top }),
        /^\*TOP IN SCRIMS\*\n_Average per game, at least 3 games_\n\n1\. \*A\* - 2W-1L \(67%\)\nTurret damage: 7\.0k \(opponents 2\.0k\)\nCS\/min: 8\.6\n\n_Last updated/);
    assert.match(await ask('!scrims adc', { top, adc: [] }), /^\*ADC IN SCRIMS\*\n\nNobody has played 3 scrims in this role yet\./);
    assert.match(await ask('!scrims mid', undefined), /Nobody has played 3 scrims/); // An older snapshot.
});

test('formatLobby shows the lanes, who is off role and what was guessed', () => {
    const lane = (role, blue, red, choice = 0) => ({ role, blue: { name: blue, choice: 0 }, red: { name: red, choice } });
    const lobby = {
        blue_chance: 51, even: true, no_rank: ['D'], guessed: [], no_roles: [],
        lanes: [lane('top', 'A', 'B', 1), lane('jungle', 'C', 'D', 5), lane('mid', 'E', 'F'), lane('adc', 'G', 'H'), lane('support', 'I', 'J')],
    };
    assert.strictEqual(formatLobby({ status: 'balanced', lobby }),
        '*BALANCED LOBBY* - Blue 51% : Red 49%\n_Blue vs Red_\n\n*Top:* A vs B _(2nd choice)_\n*Jungle:* C vs D _(not seen there yet)_\n' +
        '*Mid:* E vs F\n*ADC:* G vs H\n*Support:* I vs J\n\n8 of 10 on their first choice\n' +
        '_No rank, so rated from the group average and scrims: D_\n');
    assert.match(formatLobby({ status: 'balanced', lobby: { ...lobby, even: false } }), /^\*MOST EVEN LOBBY I FOUND\*/);
    assert.strictEqual(formatLobby({ status: 'rejected', reason: 'Because.' }), 'Because.');
});

test('formatLink shows the usual roles and those for this evening', () => {
    const roles = (usual, today = null) => formatLink({ status: 'roles', name: 'A', roles: usual, today });
    assert.strictEqual(roles(['mid', 'fill']), 'Roles for A: mid, fill.');
    assert.strictEqual(roles(['jungle'], ['adc', 'mid']), 'This evening A plays: adc, mid.\nRoles for A: jungle.');
    assert.strictEqual(roles(['jungle'], []), 'A has deregistered from scrims this evening.\nRoles for A: jungle.');
    assert.match(roles(null), /^A has no usual roles yet\. Set them with !roles/);
    assert.strictEqual(formatLink({ status: 'today', name: 'A', today: ['mid', 'adc'] }), 'This evening A plays: mid, adc.');
    assert.match(formatLink({ status: 'today', name: 'A', today: null }), /^A has not set any roles for this evening\./);
    assert.strictEqual(formatLink({ status: 'today_on', name: 'A', today: null }), 'A is back in for this evening with the usual roles.');
    assert.strictEqual(formatLink({ status: 'today_off', name: 'A', today: null }), 'A has deregistered from scrims this evening.');
});

test('mentions lists tagged people, also with disappearing messages', () => {
    const extendedTextMessage = { text: '!lobby @1', contextInfo: { mentionedJid: ['1@lid'] } };
    assert.deepStrictEqual(mentions({ message: { extendedTextMessage } }), ['1@lid']);
    assert.deepStrictEqual(mentions({ message: { ephemeralMessage: { message: { extendedTextMessage } } } }), ['1@lid']);
    assert.deepStrictEqual(mentions({ message: { conversation: '!lobby' } }), []);
});

test('formatRegister has a line per player', () => {
    assert.strictEqual(formatRegister({ status: 'registered', players: [
        { name: 'A', roles: ['adc', 'mid'] }, { name: 'B', roles: null }, { name: 'C', roles: [] }] }),
    'A is registered for this evening: adc, mid.\nB is registered for this evening: usual roles.\nC has been deregistered from scrims this evening.');
    assert.strictEqual(formatRegister({ status: 'linked_other', name: 'A#EUW' }), 'A#EUW is now linked.');
    assert.strictEqual(formatRegister({ status: 'rejected', reason: 'Because.' }), 'Because.');
});
