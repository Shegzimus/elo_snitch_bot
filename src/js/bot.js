/**
 * ELO Snitch Bot -- WhatsApp client wiring.
 *
 * This file is the impure shell: environment, session, events, replies. All the
 * logic worth testing lives in format.js, commands.js and whatsapp.js.
 */

const pino = require('pino');
const qrcode = require('qrcode-terminal');
const fsSync = require('fs');
const dotenv = require('dotenv');
const path = require('path');

const { createRateLimiter, runCommand } = require('./commands');
const { formatHelp, isScrimTypo, parseCommand, parseLink, parseLobby, parseRegister, parseRoles } = require('./format');
const { runScript } = require('./python');
const { MAX_BYTES, createQueue, importReplay } = require('./replays');
const {
    HOW_TO_LINK, HOW_TO_LOBBY, HOW_TO_REGISTER, SCRIM_HINT, formatImport, formatLink, formatLobby, formatReceived, formatRegister,
} = require('./scrim_format');
const {
    isIgnoredChat, mentions, messageText, reconnectDelay, replayDocument, senderId, withoutMessageSecrets,
} = require('./whatsapp');

// Paths resolve from this file, not the CWD, so the bot can start from anywhere.
const PROJECT_ROOT = path.resolve(__dirname, '../..');
const ENV_PATH = path.join(PROJECT_ROOT, 'config', '.env');

// The linked-device credentials. Anyone holding these files can read and send as
// the account, so the directory is ignored by both git and docker.
const AUTH_DIR = path.join(__dirname, '.wa_auth');

// Optional, because a container has no .env: Fly injects secrets as environment
// variables. Missing configuration is caught by the check below, which is the
// one that actually matters -- previously a missing file was fatal even when
// every setting was already present in the environment.
if (fsSync.existsSync(ENV_PATH)) {
    dotenv.config({ path: ENV_PATH });
}

const rawGroupId = process.env.WHATSAPP_GROUP_ID;
if (!rawGroupId) {
    console.error(`WHATSAPP_GROUP_ID is not set (looked in the environment and ${ENV_PATH})`);
    process.exit(1);
}
// The env may or may not carry the @g.us suffix.
const GROUP_ID = rawGroupId.includes('@g.us') ? rawGroupId : `${rawGroupId}@g.us`;

// Off by default: the bot restarts on every crash, and an announcement per
// restart is noise in a live group.
const ANNOUNCE_ON_START = process.env.ANNOUNCE_ON_START === 'true';

if (!fsSync.existsSync(AUTH_DIR)) {
    fsSync.mkdirSync(AUTH_DIR, { recursive: true });
}

const limiter = createRateLimiter({ windowMs: 60000, max: 5 });

// Not rate limited like commands: people send a whole evening of scrims at once.
const replays = createQueue(30);

// Baileys logs protocol chatter at info; its errors are still worth seeing.
const logger = pino({ level: process.env.BAILEYS_LOG_LEVEL || 'error' });

let reconnectAttempts = 0;
let announced = false;

function showQr(qr) {
    console.log('Scan this QR code with WhatsApp on your phone:');
    qrcode.generate(qr, { small: true });
    // Log streaming (`fly logs`) mangles the block characters often enough that
    // the art above can be unscannable. The payload is a fallback: render it
    // with any QR generator. Off by default, and worth turning straight back
    // off -- anyone holding this string can link their WhatsApp to the account,
    // and log output gets pasted into chats and issue trackers.
    if (process.env.LOG_QR_PAYLOAD === 'true') {
        console.log(`QR payload: ${qr}`);
    }
}

/**
 * Check that the configured group exists, and list the alternatives if not --
 * the fastest way to fix a wrong ID.
 *
 * Diagnostics only: commands are answered whether or not this succeeds.
 */
async function confirmGroup(sock) {
    try {
        const groups = await sock.groupFetchAllParticipating();
        if (groups[GROUP_ID]) {
            console.log(`Confirmed group: "${groups[GROUP_ID].subject}"`);
            return;
        }
        console.error(`No group matches WHATSAPP_GROUP_ID (${GROUP_ID}). Available groups:`);
        Object.values(groups).forEach((group) => console.error(`  ${group.id}  ${group.subject}`));
    } catch (error) {
        console.warn('Could not confirm the group:', error.message);
    }
}

async function onOpen(sock) {
    reconnectAttempts = 0;
    console.log(`Connected. Listening for commands in ${GROUP_ID}`);
    await confirmGroup(sock);

    // Once per process: this also runs after every reconnect.
    if (ANNOUNCE_ON_START && !announced) {
        announced = true;
        try {
            await sock.sendMessage(GROUP_ID, { text: formatHelp() });
        } catch (error) {
            console.error('Could not send the startup announcement:', error.message);
        }
    }
}

function onClose(error) {
    const statusCode = error?.output?.statusCode;
    reconnectAttempts += 1;
    const delay = reconnectDelay(statusCode, reconnectAttempts);

    if (delay === null) {
        // These credentials can never connect again, so keeping them would fail
        // on every restart. Empty the directory rather than removing it: in the
        // container it is a symlink into the volume.
        console.error('Logged out by WhatsApp. Clearing the session; restart to get a new QR code.');
        for (const name of fsSync.readdirSync(AUTH_DIR)) {
            fsSync.rmSync(path.join(AUTH_DIR, name), { recursive: true, force: true });
        }
        process.exit(1);
    }

    console.warn(`Disconnected (${statusCode ?? 'unknown'}: ${error?.message}). Reconnecting in ${delay / 1000}s.`);
    setTimeout(() => connect().catch(fatal), delay);
}

/** Store an uploaded replay and answer with its scoreboard. */
async function handleReplay(sock, message, { fileName, size }) {
    const reply = (text) => sock.sendMessage(GROUP_ID, { text }, { quoted: message });
    if (size > MAX_BYTES) {
        await reply(`That replay is too big. The limit is ${MAX_BYTES / 1024 / 1024} MB.`);
        return;
    }

    console.log(`Replay ${JSON.stringify(fileName)} received`);
    const ahead = replays.length;
    const result = replays.add(async () => {
        const { downloadMediaMessage } = await import('baileys');
        const stream = await downloadMediaMessage(message, 'stream', {}, {
            logger, reuploadRequest: sock.updateMediaMessage,
        });
        return importReplay(stream, fileName);
    });
    if (!result) {
        await reply('Too many replays are waiting. Send this one again in a few minutes.');
        return;
    }

    try {
        await reply(formatReceived(ahead));
    } catch (error) {
        // Only a courtesy: the replay is already being processed.
        console.error('Could not confirm a replay:', error.message);
    }

    let answer;
    try {
        answer = formatImport(await result);
    } catch (error) {
        console.error(`Replay ${JSON.stringify(fileName)} failed:`, error);
        answer = 'Could not save this replay. Try sending it again shortly.';
    }
    await reply(answer);
}

/** Answer !link and !unlink. */
async function handleLink(message, sender, { action, riotId }) {
    if (action === 'link' && !riotId) {
        return HOW_TO_LINK;
    }
    if (action === 'unlink' && riotId) {
        // Someone else's link. Only the account the bot runs on may remove those.
        return message.key.fromMe
            ? formatLink(await runScript('links.py', ['unlink-account', riotId]))
            : 'Send just !unlink to remove your own link.';
    }
    if (!sender) {
        return 'WhatsApp did not say who you are, so I cannot do that. Try again from your phone.';
    }
    return formatLink(await runScript('links.py', action === 'link' ? [action, sender, riotId] : [action, sender]));
}

/** Answer !roles and !today. */
async function handleRoles(sender, { action, roles }) {
    if (!sender) {
        return 'WhatsApp did not say who you are, so I cannot do that. Try again from your phone.';
    }
    return formatLink(await runScript('links.py', [action, sender, roles]));
}

/** The tagged accounts as "@lid". Links are stored under those, but a tag can arrive as a phone number. */
async function taggedIds(sock, message) {
    return Promise.all(mentions(message).map(async (jid) => {
        const lid = /@lid$/.test(jid) ? jid : await sock.signalRepository.lidMapping.getLIDForPN(jid);
        return { jid, lid: lid?.replace(/:\d+(?=@)/, '') ?? jid };
    }));
}

/** Answer !lobby and !register. */
async function handleLobby(sock, message, { action, players }) {
    if (!message.key.fromMe) {
        return `Only the owner of the bot can ${action === 'register' ? 'register other players' : 'make lobbies'}.`;
    }
    if (action === 'next') {
        return formatLobby(await runScript('lobby.py', ['next']));
    }
    if (!players) {
        return action === 'register' ? HOW_TO_REGISTER : HOW_TO_LOBBY;
    }
    let typed = players;
    const tagged = await taggedIds(sock, message);
    // The text names people by the same number as the tag.
    for (const { jid, lid } of tagged) {
        typed = typed.replaceAll(`@${jid.split('@')[0]}`, `@${lid.split('@')[0]}`);
    }
    const result = await runScript('lobby.py', [action, typed, ...tagged.map(({ lid }) => lid)]);
    return action === 'register' ? formatRegister(result) : formatLobby(result);
}

/**
 * Answer a message if it is a command in the configured group. Commands typed
 * from the linked account itself count too, which is how you test your own bot.
 */
async function handleMessage(sock, message) {
    if (message.key.remoteJid !== GROUP_ID) {
        return;
    }

    const replay = replayDocument(message);
    if (replay) {
        await handleReplay(sock, message, replay);
        return;
    }

    const body = messageText(message);
    const command = parseCommand(body);
    const link = parseLink(body);
    const roles = parseRoles(body);
    const lobby = parseLobby(body) ?? parseRegister(body);
    const typo = isScrimTypo(body);
    if (!command && !link && !roles && !lobby && !typo) {
        return; // Ordinary conversation. Say nothing.
    }

    const userId = message.key.participant || (message.key.fromMe ? 'me' : 'unknown');
    // The owner sets up a scrim with many commands in a row.
    if (!message.key.fromMe && !limiter.allow(userId)) {
        console.warn(`Rate limited: ${userId}`);
        return; // Silently, so a flood is not amplified into a reply per message.
    }

    const name = command ?? (link && `!${link.action}`) ?? (roles && `!${roles.action}`) ?? (lobby && (lobby.action === 'register' ? '!register' : '!lobby')) ?? 'unknown scrim command';
    console.log(`${name} from ${userId}`);
    const reply = (text) => sock.sendMessage(GROUP_ID, {
        // Shows "@123456" as that person's name. Only !lobby answers with tags.
        text, mentions: [...text.matchAll(/@(\d{5,})/g)].map(([, number]) => `${number}@lid`),
    }, { quoted: message });
    try {
        const sender = senderId(message, sock.user?.lid);
        let report = SCRIM_HINT;
        if (link) {
            report = await handleLink(message, sender, link);
        } else if (roles) {
            report = await handleRoles(sender, roles);
        } else if (lobby) {
            report = await handleLobby(sock, message, lobby);
        } else if (command) {
            report = await runCommand(command, { sender });
        }
        if (report) {
            await reply(report);
        }
    } catch (error) {
        console.error(`${name} failed:`, error);
        await reply(link || roles || lobby ? 'Could not do that right now. Try again shortly.'
            : 'Could not read the ELO data. Try again shortly.');
    }
}

/** Open a connection. A closed socket cannot be reused, so each retry calls this. */
async function connect() {
    const { default: makeWASocket, useMultiFileAuthState } = await import('baileys');
    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

    const sock = makeWASocket({
        auth: { creds: state.creds, keys: withoutMessageSecrets(state.keys) },
        logger,
        // Every other group's traffic would otherwise be decrypted for nothing.
        shouldIgnoreJid: (jid) => isIgnoredChat(jid, GROUP_ID),
        // The bot only answers new messages, so old chats are wasted memory.
        syncFullHistory: false,
        // Otherwise the phone stops getting notifications while the bot runs.
        markOnlineOnConnect: false,
    });

    sock.ev.on('creds.update', saveCreds);

    sock.ev.on('connection.update', ({ connection, lastDisconnect, qr }) => {
        if (qr) {
            showQr(qr);
        }
        if (connection === 'open') {
            onOpen(sock);
        } else if (connection === 'close') {
            onClose(lastDisconnect?.error);
        }
    });

    sock.ev.on('messages.upsert', ({ messages, type }) => {
        // 'append' is anything that is not live, including messages sent while
        // the bot was offline. Answering those would spam the group on restart.
        if (type !== 'notify') {
            return;
        }
        messages.forEach((message) => handleMessage(sock, message)
            .catch((error) => console.error('Could not send a reply:', error.message)));
    });
}

function fatal(error) {
    console.error('Failed to start the WhatsApp connection:', error);
    process.exit(1);
}

process.on('unhandledRejection', (reason) => {
    console.error('Unhandled rejection:', reason);
});

process.on('uncaughtException', (error) => {
    // Exit rather than continue in an unknown state; the supervisor restarts us.
    console.error('Uncaught exception:', error);
    process.exit(1);
});

console.log('Starting ELO Snitch Bot...');
connect().catch(fatal);
