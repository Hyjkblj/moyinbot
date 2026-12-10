import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

// loader.js lives at core/plugins/skills/; the skill files sit at the runtime root.
const ROOT = dirname(dirname(dirname(dirname(fileURLToPath(import.meta.url)))));
const cache = new Map();

/** Read one markdown skill file relative to the memory-agent runtime root. */
function read(name) {
  if (cache.has(name)) return cache.get(name);
  const text = readFileSync(join(ROOT, name), 'utf8');
  cache.set(name, text);
  return text;
}

/** Extract rule identifiers and their first line from a skill document. */
export function parseRules(text) {
  const rules = [];
  const lines = text.split('\n');
  for (let index = 0; index < lines.length; index += 1) {
    const match = /^### ([GSD]-\d{2}) (.+)$/u.exec(lines[index]);
    if (!match) continue;
    rules.push({ id: match[1], title: match[2].trim(), line: index + 1 });
  }
  return rules;
}

/** Strip the top-level heading and metadata block so the text can be embedded. */
function body(text) {
  const lines = text.split('\n');
  const start = lines.findIndex((line) => line.startsWith('## '));
  return (start === -1 ? lines : lines.slice(start)).join('\n').trim();
}

const SKILLS = {
  'memory-extraction': 'skills/extraction.md',
  'semantic-decomposition': 'skills/decomposition.md',
  'memory-fill': 'skills/fill.md',
  'template-variables': 'skills/template.md',
};

/**
 * Build the system prompt for one job kind.
 * Global constraints from skills.md are always included; the named skill is appended.
 */
export function buildSkillPrompt(skillId) {
  if (!Object.hasOwn(SKILLS, skillId)) throw new TypeError('Unknown memory skill');
  const global = body(read('skills.md'));
  const scoped = body(read(SKILLS[skillId]));
  return global + '\n\n---\n\n' + scoped;
}

/** Rule identifiers available to a skill, for host-side validation. */
export function skillRuleIds(skillId) {
  if (!Object.hasOwn(SKILLS, skillId)) throw new TypeError('Unknown memory skill');
  return [...parseRules(read('skills.md')), ...parseRules(read(SKILLS[skillId]))].map((rule) => rule.id);
}