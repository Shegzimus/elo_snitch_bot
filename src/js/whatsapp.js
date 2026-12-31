/**
 * Decisions about WhatsApp messages and connections. Pure, so they are tested
 * without a socket; bot.js does the I/O.
 */

// Status codes from Baileys' DisconnectReason. Copied because Baileys is an ES
// module, which this CommonJS code can only load asynchronously.
const LOGGED_OUT = 401;
const CONNECTION_REPLACED = 440;
const RESTART_REQUIRED = 515;

const MAX_DELAY_MS = 5 * 60 * 1000;

/**
 * The typed text of a message, or null for media, reactions and the like.
 *
 * Plain messages use `conversation`; replies and messages with links use
 * `extendedTextMessage`. In a chat with disappearing messages, either is wrapped
 * in `ephemeralMessage`.
 */
function messageText(message) {
    const content = message?.message?.ephemeralMessage?.message ?? message?.message;
    return content?.conversation || content?.extendedTextMessage?.text || null;
}

/** The WhatsApp ids of everyone tagged in a message. */
function mentions(message) {
    const content = message?.message?.ephemeralMessage?.message ?? message?.message;
    return content?.extendedTextMessage?.contextInfo?.mentionedJid ?? [];
}

/** The name and size of a League replay sent as a document, or null for anything else. */
function replayDocument(message) {
    const content = message?.message?.ephemeralMessage?.message ?? message?.message;
    // A document with a caption is wrapped once more.
    const document = content?.documentWithCaptionMessage?.message?.documentMessage ?? content?.documentMessage;
    const fileName = document?.fileName;
    if (!fileName || !/\.rofl$/i.test(fileName)) {
        return null;
    }
    return { fileName, size: Number(document.fileLength ?? 0) };
}

/**
 * Who sent a message, as WhatsApp's anonymous "@lid", or null if unknown.
 *
 * `own` is the bot account's id: messages typed on that account name no sender.
 * The part after the colon is the device, which differs between someone's phone
 * and their WhatsApp Web.
 */
function senderId(message, own) {
    const { fromMe, participant, participantAlt } = message.key;
    const id = (fromMe ? [own] : [participant, participantAlt]).find((jid) => /@lid$/.test(jid ?? ''));
    return id ? id.replace(/:\d+(?=@)/, '') : null;
}

/**
 * How long to wait before reconnecting, or null when the session is dead and
 * only a new QR scan will help.
 *
 * `attempt` counts from 1 and resets once a connection opens.
 */
function reconnectDelay(statusCode, attempt) {
    if (statusCode === LOGGED_OUT) {
        return null;
    }
    if (statusCode === RESTART_REQUIRED) {
        return 0; // Normal: WhatsApp asks for this straight after a QR scan.
    }
    if (statusCode === CONNECTION_REPLACED) {
        // Another copy of the bot holds this session. Reconnecting at once would
        // have the two kick each other off in a loop.
        return MAX_DELAY_MS;
    }
    return Math.min(1000 * 2 ** attempt, MAX_DELAY_MS);
}

/**
 * Wrap a Baileys key store so it does not keep per-message secrets.
 *
 * They decrypt poll votes, edits and reactions, none of which the bot reads, and
 * each is a file: one linked account wrote over 24,000 in minutes, enough to use
 * up the inodes of a 1GB volume while it still looks nearly empty.
 */
function withoutMessageSecrets(keys) {
    return {
        ...keys,
        set: ({ 'message-secret': _dropped, ...rest }) => keys.set(rest),
    };
}

/** Chats the bot never answers in. Direct chats stay: WhatsApp syncs through them. */
function isIgnoredChat(jid, groupId) {
    return jid !== groupId && /@(g\.us|broadcast|newsletter)$/.test(jid);
}

module.exports = {
    MAX_DELAY_MS, isIgnoredChat, mentions, messageText, reconnectDelay, replayDocument, senderId, withoutMessageSecrets,
};
