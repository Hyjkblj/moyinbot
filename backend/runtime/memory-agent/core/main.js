import { runCli } from './app/cli.js';
const exitCode = await runCli(process.argv.slice(2), process.env, {
    write: text => process.stdout.write(text),
    error: text => process.stderr.write(text),
});
if (exitCode !== 0)
    process.exitCode = exitCode;
//# sourceMappingURL=main.js.map