/**
 * The command table and the rate limiter.
 *
 * Adding a report means adding one entry here: which snapshot it reads and which
 * formatter renders it.
 */

const { readLatest } = require('./data');
const format = require('./format');
const scrimFormat = require('./scrim_format');

const COMMANDS = {
    '!topelo': {
        source: 'top_elo',
        render: format.formatTopElo,
        missing: 'No ranking data available!',
    },
    '!elocheck': {
        source: 'elo_changes',
        render: format.formatFullChanges,
        missing: 'No ELO changes data available!',
    },
    '!winrate': {
        source: 'winrate/solo',
        render: format.formatWinrate,
        missing: 'No winrate data available!',
    },
    '!streak': {
        source: 'weekly',
        render: format.formatStreaks,
        missing: 'No weekly data available!',
    },
    '!wanted': {
        source: 'weekly',
        render: format.formatWanted,
        missing: 'No weekly data available!',
    },
    '!climbers': {
        source: 'weekly',
        render: format.formatClimbers,
        missing: 'No weekly data available!',
    },
    '!grind': {
        source: 'weekly',
        render: format.formatGrind,
        missing: 'No weekly data available!',
    },
    '!feeders': {
        source: 'feeders',
        render: format.formatFeeders,
        missing: 'No match data available!',
    },
    '!scrims': {
        source: 'scrims',
        render: scrimFormat.formatScrims,
        missing: 'No scrim data available!',
    },
    '!scrimstats': {
        source: 'scrims',
        render: scrimFormat.formatOwnScrimStats,
        missing: 'No scrim data available!',
    },
    '!scrimstats all': {
        source: 'scrims',
        render: scrimFormat.formatScrimStats,
        missing: 'No scrim data available!',
    },
    // !scrims top, !scrims jungle and so on.
    ...Object.fromEntries(Object.keys(scrimFormat.ROLE_TITLES).map((role) => [`!scrims ${role}`, {
        source: 'scrims',
        render: (data, now) => scrimFormat.formatScrimRole(role, data, now),
        missing: 'No scrim data available!',
    }])),
    // No source: the help text does not depend on pipeline output.
    '!help': {
        render: format.formatHelp,
    },
};

/**
 * Render a command's reply, or null if the name is not a command.
 *
 * `sender` is the WhatsApp id of who asked, for replies about themselves.
 *
 * Dependencies are injectable so the table can be exercised without a
 * filesystem or a real clock.
 */
async function runCommand(name, { read = readLatest, now = new Date(), sender = null } = {}) {
    const command = COMMANDS[name];
    if (!command) {
        return null;
    }
    if (!command.source) {
        return command.render();
    }
    const data = await read(command.source);
    if (!data) {
        return command.missing;
    }
    return command.render(data, now, sender);
}

/**
 * Per-user sliding window, counted in commands rather than messages.
 *
 * The previous version metered every message in the group before checking
 * whether it was a command, so ordinary conversation exhausted the window and
 * the bot answered chatter with "Rate limit exceeded" -- then refused the real
 * command when it arrived. Callers must parse the command first and only meter
 * what they are actually about to serve.
 */
function createRateLimiter({ windowMs = 60000, max = 5 } = {}) {
    const hits = new Map();

    return {
        allow(userId, now = Date.now()) {
            const recent = (hits.get(userId) || []).filter((at) => now - at < windowMs);
            if (recent.length >= max) {
                hits.set(userId, recent);
                return false;
            }
            recent.push(now);
            hits.set(userId, recent);
            return true;
        },
    };
}

module.exports = { COMMANDS, createRateLimiter, runCommand };
