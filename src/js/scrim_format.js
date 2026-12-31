/** The scrim messages. Pure, like format.js. */

const { feederComment } = require('./feeder_comments');
const { numbered, plural, updatedLine } = require('./format');

const percent = (share) => `${Math.round(share * 100)}%`;
const thousands = (amount) => `${(amount / 1000).toFixed(1)}k`;
const score = (player) => `${player.kills}/${player.deaths}/${player.assists}`;
// Older snapshots have no grades.
const graded = (player, text) => (player.grade ? text(player.grade) : '');
const other = (side) => (side === 'blue' ? 'red' : 'blue');

/** The reply to a newly stored replay. */
function formatScoreboard(scrim) {
    const { winner, teams } = scrim;
    const won = teams[winner];
    const lost = teams[other(winner)];
    const versus = (field) => `${won[field]} : ${lost[field]}`;

    let message = `*SCRIM RESULT* - ${scrim.minutes} min\n` +
        `*${winner.toUpperCase()} WINS* - Kills ${versus('kills')} | Gold ${thousands(won.gold)} : ${thousands(lost.gold)}\n` +
        `Towers ${versus('towers')} | Dragons ${versus('dragons')} | Barons ${versus('barons')}\n`;

    for (const side of [winner, other(winner)]) {
        message += `\n*${side.toUpperCase()}*\n`;
        for (const player of scrim.players.filter(({ team }) => team === side)) {
            message += `${player.name} (${player.champion}) ${score(player)} - ${percent(player.damage_share)} damage${graded(player, (grade) => ` - *${grade}*`)}\n`;
        }
    }

    const [topDamage] = scrim.players; // Sorted by damage.
    if (!topDamage) {
        return message; // Everyone opted out.
    }
    const mostDead = scrim.players.reduce((a, b) => (b.seconds_dead > a.seconds_dead ? b : a));
    message += `\n*Best KDA:* ${scrim.best.name} (${scrim.best.kda.toFixed(2)})\n` +
        `*Most damage:* ${topDamage.name}, ${thousands(topDamage.damage)}${topDamage.won ? '' : ' and still lost'}\n` +
        `*Most time dead:* ${mostDead.name}, ${Math.floor(mostDead.seconds_dead / 60)} min ${mostDead.seconds_dead % 60} s\n`;
    if (scrim.feeder) {
        // The match number keeps the joke the same for one game.
        const joke = feederComment(scrim.feeder.kda, Number(scrim.match_id.split('_')[1]));
        message += `*Feeder:* ${scrim.feeder.name}, ${scrim.feeder.kda.toFixed(2)} KDA - _${joke}_\n`;
    }
    return message;
}

/** The immediate answer to an upload. `ahead` is how many replays must finish first. */
function formatReceived(ahead) {
    return ahead === 0
        ? 'Replay received. Processing it now...'
        : `Replay received. It will be processed after ${plural(ahead, 'other replay')}.`;
}

/** What to say about an uploaded replay, given the result scrims.py printed. */
function formatImport(result) {
    if (result.status === 'saved') {
        return formatScoreboard(result.scrim);
    }
    if (result.status === 'duplicate') {
        return `This scrim is already saved (${result.match_id}), so it was not counted again.`;
    }
    return result.reason;
}

const NO_SCRIMS = '\nNo scrims yet. Send a .rofl replay of a custom game to add one.\n';

function formatScrims(data, now = new Date()) {
    if (data.recent.length === 0) {
        return `*RECENT SCRIMS*\n${NO_SCRIMS}`;
    }
    let message = `*RECENT SCRIMS* (${data.total} saved)\n`;
    for (const [index, scrim] of data.recent.entries()) {
        const { winner, teams } = scrim;
        const names = (side) => scrim.players.filter(({ team }) => team === side).map(({ name }) => name).join(', ');
        message += `\n*${index + 1}. ${winner.toUpperCase()} won ${teams[winner].kills}-${teams[other(winner)].kills}* (${scrim.minutes} min)\n` +
            `Won: ${names(winner)}\n` +
            `Lost: ${names(other(winner))}\n`;
        if (scrim.best) {
            message += `Best KDA: ${scrim.best.name} (${scrim.best.champion}) ${score(scrim.best)}\n`;
        }
    }
    return message + updatedLine(data.timestamp, now);
}

function formatScrimStats(data, now = new Date()) {
    if (data.players.length === 0) {
        return `*SCRIM STATS*\n${NO_SCRIMS}`;
    }
    return `*SCRIM STATS* (${plural(data.total, 'scrim')})\n\n${numbered(data.players, (player) =>
        `*${player.name}* - ${player.wins}W-${player.losses}L (${player.win_rate}%)${graded(player, (grade) => ` - *${grade}*`)}\n` +
        `${player.kda.toFixed(2)} KDA, ${percent(player.damage_share)} damage, ${player.cs_per_minute.toFixed(1)} CS/min\n`)}${updatedLine(data.timestamp, now).trimStart()}`;
}

const ROLE_TITLES = { top: 'TOP', jungle: 'JUNGLE', mid: 'MID', adc: 'ADC', support: 'SUPPORT' };

/** !scrims <role>: everyone with enough games there, next to the opponents they faced. */
function formatScrimRole(role, data, now = new Date()) {
    const players = data.roles?.[role] ?? [];
    const minimum = data.min_role_games ?? 3;
    const title = `*${ROLE_TITLES[role]} IN SCRIMS*\n`;
    if (players.length === 0) {
        return `${title}\nNobody has played ${minimum} scrims in this role yet.\n${updatedLine(data.timestamp, now)}`;
    }
    const stat = ({ label, value, opponents }) =>
        `${label}: ${value}${opponents === null ? '' : ` (opponents ${opponents})`}\n`;
    return `${title}_Average per game, at least ${minimum} games_\n\n${numbered(players, (player) =>
        `*${player.name}* - ${player.wins}W-${player.losses}L (${player.win_rate}%)\n${player.stats.map(stat).join('')}`,
    )}${updatedLine(data.timestamp, now).trimStart()}`;
}

const HOW_TO_LINK = 'Send !link followed by your Riot ID, for example: !link YourName#EUW';

/** The record of whoever asked, found through their !link. */
function formatOwnScrimStats(data, now = new Date(), sender = null) {
    const link = data.links?.[sender];
    if (!link) {
        return `I don't know your League account yet.\n${HOW_TO_LINK}`;
    }
    const player = link.puuid && data.players.find(({ puuid }) => puuid === link.puuid);
    if (!player) {
        // Nobody has uploaded a scrim, or the snapshot is from before it had the date.
        return data.first_upload
            ? `You haven't played in any scrims since ${data.first_upload}.`
            : `No scrims saved for ${link.name} yet.`;
    }
    return `*${player.name.toUpperCase()} IN SCRIMS SINCE ${player.since}*\n\n` +
        `*Record:* ${player.wins}W-${player.losses}L (${player.win_rate}%)\n` +
        graded(player, (grade) => `*Average grade:* ${grade}\n`) +
        `*KDA:* ${player.kda.toFixed(2)}\n` +
        `*Damage:* ${percent(player.damage_share)} of the team\n` +
        `*CS:* ${player.cs_per_minute.toFixed(1)} per minute\n${updatedLine(data.timestamp, now)}`;
}

/** The answer to !link, !unlink, !roles and !today, given the result links.py printed. */
function formatLink(result) {
    if (result.status === 'linked') {
        return `Your WhatsApp is now linked to ${result.name}. Send !scrimstats to see your scrims performance.`;
    }
    if (result.status === 'today_off') {
        return `${result.name} has deregistered from scrims this evening.`;
    }
    if (result.status === 'today_on') {
        return `${result.name} is back in for this evening with the usual roles.`;
    }
    if (result.status === 'today') {
        return result.today ? `This evening ${result.name} plays: ${result.today.join(', ')}.`
            : `${result.name} has not set any roles for this evening. Set them with !today, for example: !today adc`;
    }
    if (result.status === 'roles') {
        const usual = result.roles ? `Roles for ${result.name}: ${result.roles.join(', ')}.`
            : `${result.name} has no usual roles yet. Set them with !roles, best first, for example: !roles jungle adc mid`;
        if (!result.today) {
            return usual;
        }
        return result.today.length === 0 ? `${result.name} has deregistered from scrims this evening.\n${usual}`
            : `This evening ${result.name} plays: ${result.today.join(', ')}.\n${usual}`;
    }
    if (result.status === 'unlinked') {
        return `${result.name} is no longer linked.`;
    }
    return result.reason;
}

const HOW_TO_LOBBY = 'Send !lobby followed by the 10 players, as tags or names with commas between them. For example:\n' +
    '!lobby @Endar @Shegz\nchibz, josh:mid, riley:support/adc, ...\n\n' +
    '!lobby next - The next best teams\n!lobby swap endar, k4t - Replace one player';

const HOW_TO_REGISTER = 'Set up other players for this evening. For example:\n' +
    '!register endar:adc/mid, josh:top - The roles they play\n' +
    '!register endar - Back in with their usual roles\n' +
    '!register endar:off - Not playing\n' +
    '!register @Endar Endar#EUW - Link someone who has not used !link';

/** The answer to !register, given the result lobby.py printed. */
function formatRegister(result) {
    if (result.status === 'linked_other') {
        return `${result.name} is now linked.`;
    }
    if (result.status !== 'registered') {
        return result.reason;
    }
    return result.players.map(({ name, roles }) => {
        if (roles?.length === 0) {
            return `${name} has been deregistered from scrims this evening.`;
        }
        return `${name} is registered for this evening: ${roles ? roles.join(', ') : 'usual roles'}.`;
    }).join('\n');
}

const LANES = { top: 'Top', jungle: 'Jungle', mid: 'Mid', adc: 'ADC', support: 'Support' };
const CHOICES = ['', ' _(2nd choice)_', ' _(3rd choice)_', ' _(4th choice)_', ' _(5th choice)_', ' _(not seen there yet)_'];

/** The answer to !lobby, given the result lobby.py printed. */
function formatLobby(result) {
    if (result.status !== 'balanced') {
        return result.reason;
    }
    const { lobby } = result;
    const player = ({ name, choice }) => `${name}${CHOICES[choice]}`;
    const lanes = lobby.lanes.map(({ role, blue, red }) => `*${LANES[role]}:* ${player(blue)} vs ${player(red)}\n`);
    const first = lobby.lanes.flatMap(({ blue, red }) => [blue, red]).filter(({ choice }) => choice === 0).length;
    const note = (names, text) => (names.length > 0 ? `_${text}: ${names.join(', ')}_\n` : '');
    return `*${lobby.even ? 'BALANCED LOBBY' : 'MOST EVEN LOBBY I FOUND'}* - Blue ${lobby.blue_chance}% : Red ${100 - lobby.blue_chance}%\n` +
        `_Blue vs Red_\n\n${lanes.join('')}\n${first} of 10 on their first choice\n` +
        (lobby.guessed.length === 10 ? '_All roles are guessed from scrims. Set yours with !roles_\n'
            : note(lobby.guessed, 'Roles guessed from scrims')) +
        note(lobby.no_roles, 'No roles known, so placed anywhere') +
        note(lobby.no_rank, 'No rank, so rated from the group average and scrims');
}

const SCRIM_HINT = 'I don\'t know that one. Try !scrims, !scrims top (or jungle, mid, adc, support), !scrimstats or !scrimstats all.';

module.exports = {
    HOW_TO_LINK, HOW_TO_LOBBY, HOW_TO_REGISTER, SCRIM_HINT, formatLobby, formatRegister, ROLE_TITLES, formatScrimRole, formatLink, formatOwnScrimStats, formatImport, formatReceived, formatScoreboard, formatScrims, formatScrimStats,
};
