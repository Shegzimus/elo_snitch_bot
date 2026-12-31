/**
 * Pure formatting and parsing. No I/O, no WhatsApp client, no clock of its own --
 * every function that needs "now" takes it as an argument so the output is
 * reproducible in tests.
 */

const { feederComment } = require('./feeder_comments');

// Every command the bot answers. Anything else is ignored in
// silence: the bot shares a group with real conversation, so replying to
// non-commands turns it into a nuisance.
const COMMAND_NAMES = [
    '!elocheck', '!winrate', '!topelo', '!streak', '!wanted', '!climbers', '!grind', '!feeders', '!scrims', '!scrims top', '!scrims jungle', '!scrims mid', '!scrims adc', '!scrims support',
    '!scrimstats', '!scrimstats all', '!help',
];

// Other names people use for a role.
const ALIASES = {
    '!scrims jg': '!scrims jungle',
    '!scrims middle': '!scrims mid',
    '!scrims bot': '!scrims adc',
    '!scrims bottom': '!scrims adc',
    '!scrims sup': '!scrims support',
    '!scrims supp': '!scrims support',
};

/**
 * Extract a command from a raw message body, or null if it isn't one.
 *
 * Deliberately strict: the whole body must be the command. "!topelo now please"
 * is not a command, so a message that merely mentions one does not trigger a
 * report.
 */
function parseCommand(body) {
    if (typeof body !== 'string') {
        return null;
    }
    const typed = body.trim().toLowerCase().replace(/\s+/g, ' ');
    const candidate = ALIASES[typed] ?? typed;
    return COMMAND_NAMES.includes(candidate) ? candidate : null;
}

/**
 * Read "!link Name#TAG" or "!unlink", or null for anything else. These are the
 * only commands with free text after them.
 */
function parseLink(body) {
    const found = typeof body === 'string' && /^!(link|unlink)(?:\s+(.+))?$/i.exec(body.trim());
    return found ? { action: found[1].toLowerCase(), riotId: found[2] ?? '' } : null;
}

/** Read "!roles jungle adc" or "!today adc", or null for anything else. */
function parseRoles(body) {
    const found = typeof body === 'string' && /^!(roles|today)(?:\s+(.+))?$/i.exec(body.trim());
    return found ? { action: found[1].toLowerCase(), roles: found[2] ?? '' } : null;
}

/** Read "!register <players>", or null for anything else. Players may be on several lines. */
function parseRegister(body) {
    const found = typeof body === 'string' && /^!register(?:\s+([\s\S]+))?$/i.exec(body.trim());
    return found ? { action: 'register', players: found[1] ?? '' } : null;
}

/** Read "!lobby <players>", "!lobby next" or "!lobby swap <out>, <in>". Players may be on several lines. */
function parseLobby(body) {
    const found = typeof body === 'string' && /^!lobby(?:\s+([\s\S]+))?$/i.exec(body.trim());
    if (!found) {
        return null;
    }
    const players = found[1] ?? '';
    if (/^next$/i.test(players)) {
        return { action: 'next', players: '' };
    }
    const swapped = /^swap(?:\s+([\s\S]+))?$/i.exec(players);
    return swapped ? { action: 'swap', players: swapped[1] ?? '' } : { action: 'new', players };
}

/**
 * True for a mistyped scrim command, like "!scrimstatsall". These have several
 * forms, so they get a hint where other near misses get silence.
 */
function isScrimTypo(body) {
    return typeof body === 'string' && /^!scrim/i.test(body.trim()) && !parseCommand(body);
}

// Written by elo_tracker.py's get_current_date_time() as
// datetime.now().strftime("%Y-%m-%d_%H-%M-%S") -- local wall-clock, no zone.
// The pipeline and the bot run on the same machine, so reading it back as local
// time is consistent.
const TIMESTAMP_PATTERN = /^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})$/;

/**
 * Parse a pipeline timestamp into a Date, or null if it is malformed.
 *
 * The previous implementation split on '_' and immediately called .split on the
 * second half, so any timestamp without an underscore threw a TypeError that
 * surfaced to the group as "Error processing ELO data".
 */
function parseTimestamp(timestamp) {
    if (typeof timestamp !== 'string') {
        return null;
    }
    const match = TIMESTAMP_PATTERN.exec(timestamp);
    if (!match) {
        return null;
    }
    const [, year, month, day, hour, minute, second] = match.map(Number);
    const date = new Date(year, month - 1, day, hour, minute, second);
    // Rejects impossible dates like 2026-02-31, which the Date constructor
    // would otherwise roll forward into March.
    if (date.getMonth() !== month - 1 || date.getDate() !== day) {
        return null;
    }
    return date;
}

function formatTimestamp(timestamp) {
    const date = parseTimestamp(timestamp);
    if (!date) {
        return '';
    }
    const pad = (value) => String(value).padStart(2, '0');
    return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())} ` +
        `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

const MINUTE = 60 * 1000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

function plural(count, noun) {
    return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

/**
 * How long ago the pipeline produced this data, in words.
 *
 * Clock skew (a timestamp in the future) reads as "just now" rather than a
 * negative age.
 */
function formatAge(timestamp, now = new Date()) {
    const date = parseTimestamp(timestamp);
    if (!date) {
        return '';
    }
    const elapsed = now.getTime() - date.getTime();
    if (elapsed < MINUTE) {
        return 'just now';
    }
    if (elapsed < HOUR) {
        return `${plural(Math.floor(elapsed / MINUTE), 'minute')} ago`;
    }
    if (elapsed < DAY) {
        return `${plural(Math.floor(elapsed / HOUR), 'hour')} ago`;
    }
    return `${plural(Math.floor(elapsed / DAY), 'day')} ago`;
}

/**
 * The trailing provenance line. Empty string when the timestamp is missing or
 * unparseable, so a bad timestamp costs the footer rather than the report.
 */
function updatedLine(timestamp, now = new Date()) {
    const formatted = formatTimestamp(timestamp);
    if (!formatted) {
        return '';
    }
    return `\n_Last updated: ${formatted} (${formatAge(timestamp, now)})_`;
}

// Promotions and demotions are the events worth reading twice, so they are the
// only ones bolded.
function emphasise(change) {
    const text = change || '';
    return text.includes('PROMOTED') || text.includes('DEMOTED') ? `*${text}*` : text;
}

function formatTopElo(data, now = new Date()) {
    const queues = [['Solo/Duo Queue', data?.solo ?? []], ['Flex Queue', data?.flex ?? []]];
    if (queues.every(([, players]) => players.length === 0)) {
        return 'No ranking data available!';
    }

    let message = '*TOP 10 HIGHEST RANKED PLAYERS*\n';
    for (const [queue, players] of queues) {
        message += `\n*${queue}:*\n`;
        if (players.length === 0) {
            message += 'No ranked players.\n';
        }
        players.forEach((player, index) => {
            message += `${index + 1}. ${player.summ_id} - ${player.tier} (${player.lp} LP)\n`;
        });
    }

    return message + updatedLine(data.timestamp, now);
}

function formatFullChanges(data, now = new Date()) {
    const changes = (data && data.changes) || [];
    if (changes.length === 0) {
        return 'No ELO changes available!';
    }

    const queues = new Map();
    changes.forEach((change) => {
        if (!queues.has(change.queue)) {
            queues.set(change.queue, []);
        }
        queues.get(change.queue).push(change);
    });

    let message = '*FULL ELO CHANGES*\n\n';
    for (const [queue, queueChanges] of queues) {
        message += `*${queue}*: \n`;
        queueChanges.forEach((change, index) => {
            message += `  ${index + 1}. ${change.summ_id}: ${change.tier} (${change.lp} LP) ${emphasise(change.change)}\n`;
        });
        message += '\n';
    }

    return message + updatedLine(data.timestamp, now);
}

function formatWinrate(data, now = new Date()) {
    const players = (data && data.changes) || [];
    if (players.length === 0) {
        return 'No winrate data available!';
    }

    const games = (player) => player.wins + player.losses;

    const byWinRate = [...players].sort((a, b) =>
        b.win_rate !== a.win_rate ? b.win_rate - a.win_rate : games(b) - games(a));

    let message = '*SOLO/DUO QUEUE WIN RATES*\n\n';
    message += '*Top 10 Players by Win Rate:*\n';
    byWinRate.slice(0, 10).forEach((player, index) => {
        message += `${index + 1}. ${player.summ_id} - ${player.tier} ${player.rank} ` +
            `(${player.win_rate}% | ${player.wins}W-${player.losses}L)\n`;
    });

    const byActivity = [...players].sort((a, b) => games(b) - games(a));
    message += '\n*Most Active Players:*\n';
    byActivity.slice(0, 5).forEach((player, index) => {
        message += `${index + 1}. ${player.summ_id} - ${games(player)} games (${player.win_rate}%)\n`;
    });

    const totalGames = players.reduce((sum, player) => sum + games(player), 0);
    const averageWinRate = players.reduce((sum, player) => sum + player.win_rate, 0) / players.length;

    message += '\n*Stats Summary:*\n';
    message += `Total Players: ${players.length}\n`;
    message += `Total Games Tracked: ${totalGames}\n`;
    message += `Average Win Rate: ${averageWinRate.toFixed(2)}%\n`;

    return message + updatedLine(data.timestamp, now);
}

// A numbered list, or `empty` when there is nothing to number.
function numbered(rows, render, empty) {
    if (rows.length === 0) {
        return `${empty}\n`;
    }
    return rows.map((row, index) => `${index + 1}. ${render(row)}\n`).join('');
}

function formatStreaks(data, now = new Date()) {
    const streak = (row) => `${row.summ_id} - ${row.games} in a row (${row.queue})`;
    return '*CURRENT STREAKS*\n' +
        `\n*Winning:*\n${numbered(data.win_streaks, streak, 'Nobody has won 3 in a row.')}` +
        `\n*Losing:*\n${numbered(data.loss_streaks, streak, 'Nobody has lost 3 in a row.')}` +
        updatedLine(data.timestamp, now);
}

function formatWanted(data, now = new Date()) {
    const [suspect, ...accomplices] = data.losers;
    if (!suspect) {
        return `*WANTED*\n\nNobody has lost LP this week. Suspicious.\n${updatedLine(data.timestamp, now)}`;
    }

    let message = `*WANTED: ${suspect.summ_id}*\n\n` +
        `*Crime:* losing ${-suspect.lp_change} LP this week\n` +
        `*Scene:* ${suspect.queue}\n` +
        `*Record:* ${suspect.wins}W-${suspect.losses}L\n` +
        `*Last seen:* ${suspect.tier} (${suspect.lp} LP)\n`;
    if (accomplices.length > 0) {
        message += `\n*Also under investigation:*\n${numbered(accomplices,
            (row) => `${row.summ_id}: ${row.lp_change} LP (${row.queue})`)}`;
    }
    return message + updatedLine(data.timestamp, now);
}

function formatClimbers(data, now = new Date()) {
    let message = '*BIGGEST CLIMBERS THIS WEEK*\n';
    for (const [queue, players] of Object.entries(data.climbers)) {
        message += `\n*${queue}:*\n${numbered(players,
            (row) => `${row.summ_id}: +${row.lp_change} LP - now ${row.tier} (${row.lp} LP)`,
            'Nobody climbed.')}`;
    }
    return message + updatedLine(data.timestamp, now);
}

function formatGrind(data, now = new Date()) {
    return `*MOST GAMES THIS WEEK*\n\n${numbered(data.grinders,
        (row) => `${row.summ_id} - ${plural(row.wins + row.losses, 'game')} (${row.wins}W-${row.losses}L)`,
        'Nobody has played ranked.')}${updatedLine(data.timestamp, now)}`;
}

// The pipeline runs hourly, so by now it has failed several times in a row.
const STALE_AFTER = 3 * HOUR;

function formatFeeders(data, now = new Date()) {
    const updated = parseTimestamp(data.timestamp);
    // New jokes with every hourly update, but the same ones if asked twice in between.
    const hour = updated ? Math.floor(updated / HOUR) : 0;

    let message = '*FEEDERS OF THE DAY*\n';
    for (const [index, game] of data.feeders.entries()) {
        message += `\n*${index + 1}. ${game.summ_id}* - ${game.kills}/${game.deaths}/${game.assists} (${game.kda.toFixed(2)} KDA) - _${feederComment(game.kda, hour + index)}_\n` +
            `${game.champion}, ${game.won ? 'won' : 'lost'} in ${game.minutes} min (${game.queue})\n`;
    }
    if (data.feeders.length === 0) {
        // An empty list only clears everyone if the pipeline is still looking.
        message += updated && now - updated < STALE_AFTER
            ? '\nNobody fed in the last 24 hours. Suspicious.\n'
            : '\nThe match data is out of date, so nobody can be exposed right now.\n';
    }
    return message + updatedLine(data.timestamp, now);
}

function formatHelp() {
    return `*ELO SNITCH BOT*

*Ranked*
!elocheck - Everyone's ELO change in the last 12 hours
!topelo - Top 10 highest ranked players
!winrate - Solo/duo win rates

*Fame and shame*
_Ranked games, last 7 days unless noted_
!streak - Who is on a win or loss streak
!climbers - Biggest LP gains
!grind - Most games played
!wanted - Biggest LP loser
!feeders - Worst KDAs _(last 24 hours)_

*Scrims*
_SR only_
!scrims - The latest scrims
!scrims top - Best in a role _(or jungle, mid, adc, support)_
!scrimstats - Your own record in scrims
!scrimstats all - Everyone's record in scrims
!lobby - Balanced teams from 10 players _(owner of the bot only)_
!register - Set up other players for the evening _(owner of the bot only)_
_To add a scrim, send its .rofl replay here as a document and keep the original file name._

*Your account*
_Needed once, for your own !scrimstats_
!link Name#TAG - Link your WhatsApp to your Riot ID
!unlink - Remove the link
!roles jungle adc mid - Every role you play, best first _(end with fill for any)_
!today adc - Only for this evening _(!today off if you are not playing, !today on to undo)_

*Other*
!help - This message`;
}

module.exports = {
    COMMAND_NAMES,
    formatAge,
    formatClimbers,
    formatFeeders,
    formatFullChanges,
    formatGrind,
    formatHelp,
    formatStreaks,
    formatTimestamp,
    formatTopElo,
    formatWanted,
    formatWinrate,
    isScrimTypo,
    numbered,
    parseCommand,
    parseLink,
    parseLobby,
    parseRegister,
    parseRoles,
    parseTimestamp,
    plural,
    updatedLine,
    updatedLine,
};
