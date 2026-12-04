const valueOptions = new Map([
    ['--session', 'sessionId'],
    ['--model', 'model'],
    ['--base-url', 'baseUrl'],
    ['--data-dir', 'dataDir'],
]);
/** Parse the small, stable CLI surface without consuming flags intended as prompt text. */
export function parseArgs(argv) {
    const options = { prompt: '', help: false };
    const prompt = [];
    for (let index = 0; index < argv.length; index += 1) {
        const token = argv[index];
        if (token === undefined)
            continue;
        if (token === '--help' || token === '-h') {
            options.help = true;
            continue;
        }
        const optionKey = valueOptions.get(token);
        if (optionKey !== undefined) {
            const value = argv[index + 1];
            if (value === undefined || value.startsWith('--')) {
                throw new Error(`Option ${token} requires a value`);
            }
            options[optionKey] = value;
            index += 1;
            continue;
        }
        if (token.startsWith('-')) {
            throw new Error(`Unknown option: ${token}`);
        }
        prompt.push(token);
    }
    options.prompt = prompt.join(' ').trim();
    if (!options.help && options.prompt.length === 0) {
        throw new Error('A prompt is required; pass --help to see usage');
    }
    return options;
}
//# sourceMappingURL=parse-args.js.map