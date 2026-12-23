/** Verify model results against the reference-only obligations issued by the host. */
export type ComparisonPhase = 'align' | 'compare';
export type BusinessEntityContext = {
  entityType: string;
  identifiers: Record<string, string>;
  identifierNamespace?: string;
  qualifiers?: Record<string, string>;
  evidenceRefs?: string[];
  evidenceByField?: Record<string, string[]>;
  [key: string]: unknown;
};
export type ComparisonPair = {
  pairRef: string;
  targetRef: string;
  observationRef: string;
  candidateRef?: string;
  observationValue?: unknown;
  observationLabel?: string;
  observationContext?: { businessEntities?: BusinessEntityContext[]; [key: string]: unknown };
  descriptor?: { subjectIdentity?: BusinessEntityContext; [key: string]: unknown };
};
export type ComparisonBatch = {
  protocolVersion: 3;
  phase: ComparisonPhase;
  snapshotRef: string;
  batchRef: string;
  pairs: ComparisonPair[];
  alignmentContextVersion?: 1;
  ruleText?: string;
};

type Alignment = Pick<ComparisonPair, 'pairRef' | 'observationRef'> & {
  targetRefs: [string];
  identity: 'same_fact' | 'unrelated' | 'identity_unconfirmed';
};
type Decision = Pick<ComparisonPair, 'pairRef' | 'targetRef' | 'observationRef'> & {
  candidateRef: string;
  status: 'match' | 'incompatible' | 'value_unresolved';
  valueSpan?: [number, number];
};
type ComparisonPage = Pick<ComparisonBatch, 'protocolVersion' | 'phase' | 'snapshotRef' | 'batchRef'> & {
  alignments: Alignment[];
  decisions: Decision[];
  coveredPairs: string[];
  remainingPairs: string[];
};

// Every required key must be present. Extra keys a model volunteers (for example an
// empty 'result' array or a comment) are ignored rather than failing the whole job;
// references, coverage and values are still checked by the callers below.
function record(value: unknown, keys: string[], optional?: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)
      || keys.some(key => !Object.hasOwn(value, key))) {
    throw new TypeError('Invalid consistency record');
  }
  return value as Record<string, unknown>;
}

function references(value: unknown): Set<string> {
  if (!Array.isArray(value) || value.some(ref => typeof ref !== 'string' || !ref)
      || new Set(value).size !== value.length) {
    throw new TypeError('Invalid consistency reference list');
  }
  return new Set(value);
}

function validateSpan(value: unknown, span: unknown) {
  if (typeof value !== 'string' || !Array.isArray(span) || span.length !== 2
      || span.some(offset => !Number.isSafeInteger(offset))) {
    throw new TypeError('Invalid consistency observation span');
  }
  // Spans use Unicode code points so Python and Node slice the same text.
  const points = Array.from(value);
  const [start, end] = span;
  const fragment = points.slice(start, end).join('');
  if (start < 0 || end <= start || end > points.length || !fragment.trim()
      || value.indexOf(fragment) !== value.lastIndexOf(fragment)) {
    throw new TypeError('Invalid consistency observation span');
  }
}

export function validateComparisonPage(batch: ComparisonBatch, output: unknown): ComparisonPage {
  const header = ['protocolVersion', 'phase', 'snapshotRef', 'batchRef'] as const;
  const page = record(output, [...header, 'alignments', 'decisions', 'coveredPairs', 'remainingPairs']);
  if (page.protocolVersion !== 3 || header.some(key => page[key] !== batch[key])
      || (batch.phase !== 'align' && batch.phase !== 'compare')) {
    throw new TypeError('Consistency response does not match its batch');
  }
  const issued = new Map(batch.pairs.map(pair => [pair.pairRef, pair]));
  const covered = references(page.coveredPairs);
  const remaining = references(page.remainingPairs);
  const align = batch.phase === 'align';
  const rows = align ? page.alignments : page.decisions;
  const unused = align ? page.decisions : page.alignments;
  if (issued.size !== batch.pairs.length || covered.size + remaining.size !== issued.size
      || [...covered, ...remaining].some(ref => !issued.has(ref))
      || [...covered].some(ref => remaining.has(ref))
      || !Array.isArray(rows) || !Array.isArray(unused) || unused.length) {
    throw new TypeError('Invalid consistency coverage');
  }
  const seen = new Set<string>();
  for (const raw of rows) {
    const row = align
      ? record(raw, ['pairRef', 'targetRefs', 'observationRef', 'identity'])
      : record(raw, ['pairRef', 'targetRef', 'observationRef', 'candidateRef', 'status'], 'valueSpan');
    const ref = row.pairRef;
    const pair = typeof ref === 'string' ? issued.get(ref) : undefined;
    if (typeof ref !== 'string' || !pair || !covered.has(ref) || seen.has(ref)
        || row.observationRef !== pair.observationRef) {
      throw new TypeError('Unissued or duplicate consistency decision');
    }
    seen.add(ref);
    if (align) {
      if (!Array.isArray(row.targetRefs) || row.targetRefs.length !== 1 || row.targetRefs[0] !== pair.targetRef
          || (row.identity !== 'same_fact' && row.identity !== 'unrelated' && row.identity !== 'identity_unconfirmed')) {
        throw new TypeError('Invalid consistency alignment');
      }
    } else {
      if (row.targetRef !== pair.targetRef || row.candidateRef !== pair.candidateRef
          || (row.status !== 'match' && row.status !== 'incompatible' && row.status !== 'value_unresolved')) {
        throw new TypeError('Invalid consistency candidate');
      }
      if (Object.hasOwn(row, 'valueSpan')) validateSpan(pair.observationValue, row.valueSpan);
    }
  }
  if (seen.size !== covered.size) throw new TypeError('Missing covered consistency decision');
  return output as ComparisonPage;
}
