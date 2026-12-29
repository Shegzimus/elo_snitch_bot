/** Running a Python script that prints one JSON object. */

const { execFile } = require('child_process');
const path = require('path');
const { promisify } = require('util');

const PYTHON = process.env.PYTHON_BIN || 'python3';

/** Resolves to the printed object. No shell, so arguments cannot be read as commands. */
async function runScript(script, args, { python = PYTHON } = {}) {
    const file = path.resolve(__dirname, '../python', script);
    const { stdout } = await promisify(execFile)(python, [file, ...args], { timeout: 90000 });
    return JSON.parse(stdout);
}

module.exports = { runScript };
