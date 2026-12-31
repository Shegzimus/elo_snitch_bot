/**
 * The pure layer: command parsing, timestamps, and the three report formatters.
 *
 * Run with `npm test` (node --test, no test framework installed).
 */

const test = require('node:test');
const assert = require('node:assert');

const {
    formatAge,
    formatFullChanges,
    COMMAND_NAMES,
    formatClimbers,
    formatFeeders,
    formatGrind,
    formatHelp,
    formatStreaks,
    formatTimestamp,
    formatTopElo,
    formatWanted,
    formatWinrate,
    isScrimTypo,
    parseCommand,
    parseLink,
    parseLobby,
    parseRegister,
    parseRoles,
    parseTimestamp,
    updatedLine,
} = require('../../src/js/format');

// A fixed "now" so relative ages are reproducible. Local time, matching what
// elo_tracker.py writes.
const NOW = new Date(2026, 7, 8, 21, 32, 50); // 2026-08-08 21:32:50
const STAMP = '2026-08-08_21-32-50';

// --- parseCommand ------------------------------------------------------------

test('parseCommand accepts every command', () => {
    for (const name of COMMAND_NAMES) {
        assert.strictEqual(parseCommand(name), name);
    }
});

test('parseCommand is case insensitive and tolerates surrounding whitespace', () => {
    assert.strictEqual(parseCommand('  !TopElo \n'), '!topelo');
    assert.strictEqual(parseCommand('!WINRATE'), '!winrate');
});

test('parseCommand rejects near misses', () => {
    for (const body of ['!topelo2', 'topelo', '!top elo', '!!topelo', '!elo']) {
        assert.strictEqual(parseCommand(body), null, body);
    }
});

test('parseCommand rejects a command merely mentioned inside a sentence', () => {
    // Otherwise "does !topelo still work?" fires a full report.
    assert.strictEqual(parseCommand('does !topelo still work?'), null);
});

test('parseCommand ignores ordinary conversation', () => {
    for (const body of ['gg', 'who queued', '', '   ', 'hello!']) {
        assert.strictEqual(parseCommand(body), null, JSON.stringify(body));
    }
});

test('parseCommand survives non-string bodies', () => {
    for (const body of [null, undefined, 42, {}]) {
        assert.strictEqual(parseCommand(body), null);
    }
});

// --- timestamps --------------------------------------------------------------

test('parseTimestamp reads the pipeline format as local time', () => {
    assert.deepStrictEqual(parseTimestamp(STAMP), NOW);
});

test('parseTimestamp returns null for malformed input instead of throwing', () => {
    // The old formatTimestamp did "ts.split('_')[1].split('-')" and threw a
    // TypeError on anything without an underscore, which reached the group as
    // "Error processing ELO data".
    for (const bad of ['2026-08-08', '', 'not-a-timestamp', null, undefined, 42, '2026-13-01_00-00-00']) {
        assert.strictEqual(parseTimestamp(bad), null, JSON.stringify(bad));
    }
});

test('parseTimestamp rejects a date that does not exist', () => {
    // new Date(2026, 1, 31) silently rolls forward to 3 March.
    assert.strictEqual(parseTimestamp('2026-02-31_10-00-00'), null);
});

test('formatTimestamp renders zero-padded local time', () => {
    assert.strictEqual(formatTimestamp('2026-01-02_03-04-05'), '2026/01/02 03:04:05');
});

test('formatTimestamp returns empty string rather than throwing on bad input', () => {
    assert.strictEqual(formatTimestamp('garbage'), '');
    assert.strictEqual(formatTimestamp(undefined), '');
});

// --- relative age ------------------------------------------------------------

test('formatAge describes how stale the snapshot is', () => {
    const cases = [
        [new Date(2026, 7, 8, 21, 33, 20), 'just now'],       // +30s
        [new Date(2026, 7, 8, 21, 33, 50), '1 minute ago'],
        [new Date(2026, 7, 8, 21, 47, 50), '15 minutes ago'],
        [new Date(2026, 7, 8, 22, 32, 50), '1 hour ago'],
        [new Date(2026, 7, 9, 0, 32, 50), '3 hours ago'],
        [new Date(2026, 7, 9, 21, 32, 50), '1 day ago'],
        [new Date(2026, 7, 11, 21, 32, 50), '3 days ago'],
    ];
    for (const [now, expected] of cases) {
        assert.strictEqual(formatAge(STAMP, now), expected, now.toISOString());
    }
});

test('formatAge reports a future timestamp as just now rather than negative', () => {
    assert.strictEqual(formatAge(STAMP, new Date(2026, 7, 8, 20, 0, 0)), 'just now');
});

test('updatedLine carries both the absolute time and the age', () => {
    const line = updatedLine(STAMP, new Date(2026, 7, 9, 0, 32, 50));
    assert.strictEqual(line, '\n_Last updated: 2026/08/08 21:32:50 (3 hours ago)_');
});

test('updatedLine is empty when the timestamp is missing or unparseable', () => {
    assert.strictEqual(updatedLine(undefined, NOW), '');
    assert.strictEqual(updatedLine('garbage', NOW), '');
});

// --- fixtures ----------------------------------------------------------------

const eloData = {
    timestamp: STAMP,
    changes: [
        {
            summ_id: 'AJsBigBackClock',
            queue: 'Solo/Duo Queue',
            tier: 'MASTER I',
            lp: 6,
            change: '+35 LP - PROMOTED from DIAMOND to MASTER',
        },
        {
            summ_id: 'Sadme17',
            queue: 'Solo/Duo Queue',
            tier: 'PLATINUM IV',
            lp: 4,
            change: '+25 LP',
        },
        {
            summ_id: 'Rahzzcal',
            queue: 'Flex Queue',
            tier: 'EMERALD II',
            lp: 95,
            change: '-14 LP',
        },
    ],
};

const winrateData = {
    timestamp: STAMP,
    changes: [
        { summ_id: 'Ajax d great', tier: 'GOLD', rank: 'I', wins: 30, losses: 20, win_rate: 60 },
        { summ_id: 'Sadme17', tier: 'PLATINUM', rank: 'IV', wins: 5, losses: 5, win_rate: 50 },
        { summ_id: 'Rahzzcal', tier: 'EMERALD', rank: 'II', wins: 40, losses: 40, win_rate: 50 },
    ],
};

// --- formatTopElo ------------------------------------------------------------

test('formatTopElo numbers each queue separately', () => {
    const message = formatTopElo({
        timestamp: STAMP,
        solo: [{ summ_id: 'A', tier: 'MASTER', lp: 120 }, { summ_id: 'B', tier: 'GOLD II', lp: 7 }],
        flex: [{ summ_id: 'B', tier: 'SILVER I', lp: 0 }],
    }, NOW);

    assert.match(message, /^\*TOP 10 HIGHEST RANKED PLAYERS\*/);
    assert.match(message, /\*Solo\/Duo Queue:\*\n1\. A - MASTER \(120 LP\)\n2\. B - GOLD II \(7 LP\)\n/);
    assert.match(message, /\*Flex Queue:\*\n1\. B - SILVER I \(0 LP\)\n/);
    assert.match(message, /_Last updated: 2026\/08\/08 21:32:50/);
});

test('formatTopElo handles one empty queue, and no data at all', () => {
    const message = formatTopElo({ timestamp: STAMP, solo: [{ summ_id: 'A', tier: 'GOLD II', lp: 7 }], flex: [] }, NOW);
    assert.match(message, /\*Flex Queue:\*\nNo ranked players\./);
    assert.strictEqual(formatTopElo({ solo: [], flex: [] }, NOW), 'No ranking data available!');
    assert.strictEqual(formatTopElo(null, NOW), 'No ranking data available!');
});

// --- formatFullChanges -------------------------------------------------------

test('formatFullChanges groups players under their queue', () => {
    const message = formatFullChanges(eloData, NOW);

    assert.match(message, /\*Solo\/Duo Queue\*: \n {2}1\. AJsBigBackClock/);
    assert.match(message, /\*Flex Queue\*: \n {2}1\. Rahzzcal/);
    // Numbering restarts within each queue.
    assert.match(message, / {2}2\. Sadme17: PLATINUM IV \(4 LP\) \+25 LP/);
});

test('formatFullChanges bolds demotions as well as promotions', () => {
    const demoted = {
        timestamp: STAMP,
        changes: [{ summ_id: 'X', queue: 'Solo/Duo Queue', tier: 'GOLD IV', lp: 0, change: '-40 LP - DEMOTED from PLATINUM to GOLD' }],
    };
    assert.match(formatFullChanges(demoted, NOW), /\*-40 LP - DEMOTED from PLATINUM to GOLD\*/);
});

test('formatFullChanges handles an empty snapshot', () => {
    assert.strictEqual(formatFullChanges({ changes: [] }, NOW), 'No ELO changes available!');
    assert.strictEqual(formatFullChanges(null, NOW), 'No ELO changes available!');
});

test('formatFullChanges survives a snapshot with no timestamp', () => {
    const message = formatFullChanges({ changes: eloData.changes }, NOW);
    assert.match(message, /AJsBigBackClock/);
    assert.ok(!message.includes('Last updated'));
});

// --- formatWinrate -----------------------------------------------------------

test('formatWinrate ranks by win rate, breaking ties on games played', () => {
    const message = formatWinrate(winrateData, NOW);

    assert.match(message, /1\. Ajax d great - GOLD I \(60% \| 30W-20L\)/);
    // Rahzzcal and Sadme17 both sit at 50%; the busier player ranks higher.
    assert.match(message, /2\. Rahzzcal - EMERALD II \(50% \| 40W-40L\)/);
    assert.match(message, /3\. Sadme17 - PLATINUM IV \(50% \| 5W-5L\)/);
});

test('formatWinrate lists the most active players by total games', () => {
    const message = formatWinrate(winrateData, NOW);
    const activity = message.split('*Most Active Players:*')[1];

    assert.match(activity, /1\. Rahzzcal - 80 games \(50%\)/);
    assert.match(activity, /2\. Ajax d great - 50 games \(60%\)/);
});

test('formatWinrate summarises totals', () => {
    const message = formatWinrate(winrateData, NOW);

    assert.match(message, /Total Players: 3\n/);
    assert.match(message, /Total Games Tracked: 140\n/);
    assert.match(message, /Average Win Rate: 53\.33%\n/);
});

test('formatWinrate handles an empty roster without dividing by zero', () => {
    assert.strictEqual(formatWinrate({ changes: [] }, NOW), 'No winrate data available!');
    assert.strictEqual(formatWinrate(null, NOW), 'No winrate data available!');
});

// --- help --------------------------------------------------------------------

test('formatHelp names every command the bot answers', () => {
    const message = formatHelp();
    for (const name of COMMAND_NAMES) {
        // The roles share one line: "!scrims top - ... (or jungle, mid, ...)".
        assert.ok(message.includes(name.replace(/^!scrims (?!top)/, '')), name);
    }
});

// --- weekly reports ----------------------------------------------------------

const loser = (summ_id, lp_change) => ({
    summ_id, lp_change, queue: 'Solo/Duo Queue', tier: 'SILVER IV', lp: 89, wins: 0, losses: 6,
});
const weekly = {
    timestamp: STAMP,
    win_streaks: [],
    loss_streaks: [{ summ_id: 'TK HYDRA', queue: 'Solo/Duo Queue', games: 6 }],
    losers: [loser('TK HYDRA', -139), loser('SRM Kanedi', -76)],
    climbers: {
        'Solo/Duo Queue': [{ summ_id: 'Nigerian Lotus', lp_change: 49, tier: 'GOLD II', lp: 60 }],
        'Flex Queue': [],
    },
    grinders: [{ summ_id: 'Lord Loyesco', wins: 7, losses: 9 }, { summ_id: 'B', wins: 1, losses: 0 }],
};
const emptyWeek = {
    timestamp: STAMP, win_streaks: [], loss_streaks: [], losers: [], climbers: { 'Flex Queue': [] }, grinders: [],
};

test('formatStreaks separates winning from losing', () => {
    assert.match(formatStreaks(weekly, NOW),
        /\*Winning:\*\nNobody has won 3 in a row\.\n\n\*Losing:\*\n1\. TK HYDRA - 6 in a row \(Solo\/Duo Queue\)\n/);
});

test('formatWanted names one suspect and lists the rest', () => {
    const message = formatWanted(weekly, NOW);
    assert.match(message, /^\*WANTED: TK HYDRA\*/);
    assert.match(message, /losing 139 LP this week/);
    assert.match(message, /\*Record:\* 0W-6L\n\*Last seen:\* SILVER IV \(89 LP\)/);
    assert.match(message, /investigation:\*\n1\. SRM Kanedi: -76 LP \(Solo\/Duo Queue\)/);
});

test('formatWanted leaves out the runners-up when there are none', () => {
    assert.doesNotMatch(formatWanted({ ...weekly, losers: [loser('X', -5)] }, NOW), /investigation/);
});

test('formatClimbers lists each queue', () => {
    const message = formatClimbers(weekly, NOW);
    assert.match(message, /\*Solo\/Duo Queue:\*\n1\. Nigerian Lotus: \+49 LP - now GOLD II \(60 LP\)\n/);
    assert.match(message, /\*Flex Queue:\*\nNobody climbed\.\n/);
});

test('formatGrind counts games and handles a single one', () => {
    const message = formatGrind(weekly, NOW);
    assert.match(message, /1\. Lord Loyesco - 16 games \(7W-9L\)\n2\. B - 1 game \(1W-0L\)\n/);
});

test('the weekly reports survive a week with no games', () => {
    for (const render of [formatStreaks, formatWanted, formatClimbers, formatGrind]) {
        assert.match(render(emptyWeek, NOW), /Nobody[^]*_Last updated: 2026\/08\/08/);
    }
});

// --- !feeders ----------------------------------------------------------------

const fed = {
    summ_id: 'TK HYDRA', champion: 'Miss Fortune', queue: 'Solo/Duo Queue',
    kills: 1, deaths: 10, assists: 4, kda: 0.5, won: false, minutes: 24,
};

test('formatFeeders shows the score, champion and result', () => {
    const message = formatFeeders({ timestamp: STAMP, feeders: [fed, { ...fed, summ_id: 'B', won: true }] }, NOW);
    assert.match(message, /^\*FEEDERS OF THE DAY\*\n\n\*1\. TK HYDRA\* - 1\/10\/4 \(0\.50 KDA\) - _.+_\nMiss Fortune, lost in 24 min \(Solo\/Duo Queue\)\n/);
    assert.match(message, /\n\n\*2\. B\* - .*\nMiss Fortune, won in 24 min/);
});

test('formatFeeders gives equal KDAs different jokes, and keeps them until the next update', () => {
    const jokes = (timestamp, now) =>
        formatFeeders({ timestamp, feeders: [fed, fed] }, now).match(/ - _.+_/g);
    const [first, second] = jokes(STAMP, NOW);
    assert.notStrictEqual(first, second);
    assert.deepStrictEqual(jokes(STAMP, new Date(NOW.getTime() + 30 * 60 * 1000)), [first, second]);
    assert.notStrictEqual(jokes('2026-08-08_22-32-50', NOW)[0], first);
    assert.doesNotMatch(formatFeeders({ timestamp: 'bad', feeders: [fed] }, NOW), /undefined/);
});

test('formatFeeders only clears everyone while the data is fresh', () => {
    const empty = { timestamp: STAMP, feeders: [] };
    assert.match(formatFeeders(empty, NOW), /Nobody fed in the last 24 hours/);
    const later = new Date(NOW.getTime() + 4 * 60 * 60 * 1000);
    assert.match(formatFeeders(empty, later), /out of date/);
    assert.doesNotMatch(formatFeeders(empty, later), /Nobody fed/);
    assert.match(formatFeeders({ ...empty, timestamp: 'bad' }, NOW), /out of date/);
});

test('formatHelp lists the scrim commands in their own section', () => {
    const sections = Object.fromEntries(formatHelp().split('\n\n').slice(1)
        .map((section) => [section.split('\n')[0], section.match(/^!\w+( all| top)?/gm)]));
    assert.deepStrictEqual(sections['*Scrims*'], ['!scrims', '!scrims top', '!scrimstats', '!scrimstats all', '!lobby', '!register']);
    assert.deepStrictEqual(Object.values(sections).flat().sort(), [...COMMAND_NAMES.filter((name) => !/^!scrims (?!top)/.test(name)), '!link', '!lobby', '!register', '!roles', '!today', '!unlink'].sort());
});

test('parseLink reads the Riot ID as typed, spaces included', () => {
    assert.deepStrictEqual(parseLink(' !Link Lord Loyesco#EUW '), { action: 'link', riotId: 'Lord Loyesco#EUW' });
    assert.deepStrictEqual(parseLink('!link'), { action: 'link', riotId: '' });
    assert.deepStrictEqual(parseLink('!UNLINK'), { action: 'unlink', riotId: '' });
    for (const body of ['!linked', 'use !link', '!link a\nb', '!help', '', null]) {
        assert.strictEqual(parseLink(body), null, body);
    }
});

test('parseCommand accepts !scrimstats all but no other extra words', () => {
    assert.strictEqual(parseCommand('!ScrimStats  All'), '!scrimstats all');
    assert.strictEqual(parseCommand('!scrimstats please'), null);
});

test('parseCommand knows the roles and their other names', () => {
    assert.strictEqual(parseCommand('!Scrims  Top'), '!scrims top');
    assert.strictEqual(parseCommand('!scrims bot'), '!scrims adc');
    assert.strictEqual(parseCommand('!scrims supp'), '!scrims support');
    assert.strictEqual(parseCommand('!scrims tomorrow?'), null);
});

test('isScrimTypo catches near misses of the scrim commands only', () => {
    for (const body of ['!scrimstatsall', '!scrimstats please', '!scrims toplane', '!Scrim']) {
        assert.strictEqual(isScrimTypo(body), true, body);
    }
    for (const body of ['!scrimstats all', '!scrims', '!scrims jg', 'any scrims?', 'what does !scrims do', '!topelo2', null]) {
        assert.strictEqual(isScrimTypo(body), false, String(body));
    }
});

test('parseLobby reads players over several lines, next and swap', () => {
    assert.deepStrictEqual(parseLobby('!Lobby @1234567 @7654321\nchibz, josh'), { action: 'new', players: '@1234567 @7654321\nchibz, josh' });
    assert.deepStrictEqual(parseLobby('!lobby\nchibz\njosh'), { action: 'new', players: 'chibz\njosh' });
    assert.deepStrictEqual(parseLobby('!lobby'), { action: 'new', players: '' });
    assert.deepStrictEqual(parseLobby('!lobby Next '), { action: 'next', players: '' });
    assert.deepStrictEqual(parseLobby('!lobby swap Endar, k4t'), { action: 'swap', players: 'Endar, k4t' });
    for (const body of ['!lobbyist', 'who is in the !lobby', null]) {
        assert.strictEqual(parseLobby(body), null, String(body));
    }
});

test('parseRoles reads !roles and !today as typed', () => {
    assert.deepStrictEqual(parseRoles('!Roles jungle adc mid'), { action: 'roles', roles: 'jungle adc mid' });
    assert.deepStrictEqual(parseRoles('!roles'), { action: 'roles', roles: '' });
    assert.deepStrictEqual(parseRoles(' !TODAY off'), { action: 'today', roles: 'off' });
    for (const body of ['!rolesmid', 'scrims !today?', '!todays', null]) {
        assert.strictEqual(parseRoles(body), null, String(body));
    }
});

test('parseRegister reads players over several lines', () => {
    assert.deepStrictEqual(parseRegister('!Register endar:adc,\njosh'), { action: 'register', players: 'endar:adc,\njosh' });
    assert.deepStrictEqual(parseRegister('!register'), { action: 'register', players: '' });
    for (const body of ['!registered', 'please !register me', null]) {
        assert.strictEqual(parseRegister(body), null, String(body));
    }
});
