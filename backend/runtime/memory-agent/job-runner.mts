// Node 24 entry point; extraction and document tool orchestration live in TS Core.
import { main } from './core/plugins/memory/job-runner.js';

main().catch(() => {
  process.stderr.write('Memory extraction job failed.\n');
  process.exitCode = 1;
});
