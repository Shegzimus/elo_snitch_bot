/**
 * Turning an uploaded replay into a stored scrim: save it to a temporary file,
 * hand it to scrims.py, and pass on the result.
 */

const { execFile } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { Transform } = require('stream');
const { pipeline } = require('stream/promises');
const { promisify } = require('util');

const SCRIPT = path.resolve(__dirname, '../python/scrims.py');
const PYTHON = process.env.PYTHON_BIN || 'python3';

// Replays are about 20 MB.
const MAX_BYTES = 50 * 1024 * 1024;

/** Fails once more than `max` bytes pass through; the size WhatsApp reports is only a claim. */
function limitBytes(max) {
    let seen = 0;
    return new Transform({
        transform(chunk, _encoding, done) {
            seen += chunk.length;
            done(seen > max ? new Error(`Replay is larger than ${max} bytes`) : null, chunk);
        },
    });
}

/** Store a replay from a readable stream. Resolves to the object scrims.py prints. */
async function importReplay(stream, fileName, { python = PYTHON, script = SCRIPT, max = MAX_BYTES } = {}) {
    const folder = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'replay-'));
    try {
        const file = path.join(folder, 'replay.rofl');
        await pipeline(stream, limitBytes(max), fs.createWriteStream(file));
        // No shell, so the sender's file name cannot be read as a command.
        const { stdout } = await promisify(execFile)(python, [script, file, fileName], { timeout: 90000 });
        return JSON.parse(stdout);
    } finally {
        await fs.promises.rm(folder, { recursive: true, force: true });
    }
}

/**
 * Runs tasks one at a time, so a backlog sent at once does not fill the memory
 * or the disk. `add` returns null when too many are already waiting. `length`
 * includes the task that is running.
 */
function createQueue(max) {
    let waiting = 0;
    let last = Promise.resolve();
    return {
        get length() {
            return waiting;
        },
        add(task) {
            if (waiting >= max) {
                return null;
            }
            waiting += 1;
            const result = last.then(task).finally(() => { waiting -= 1; });
            last = result.catch(() => {});
            return result;
        },
    };
}

module.exports = { MAX_BYTES, createQueue, importReplay };
