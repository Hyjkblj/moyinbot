"""Evidence-bound legacy graph repair through the existing single writer."""
from __future__ import annotations

import copy
import re
from collections import Counter
from datetime import UTC, datetime

from app.core.database import get_connection
from app.core.extension_state import command, current_state, subject_key
from app.domain.memory_entity_graph import graph_digest, taxonomy_snapshot, validate_entity
from app.domain.memory_semantic_parts import verified_part
from app.repositories import memory_agent_queries as queries
from app.repositories.memory_entity_evidence import _source_fields, literal_text
from app.repositories.memory_graph_projection import _graph_evidence, _load_sessions

VERSION = 'legacy-graph-v1'
TYPE_BY_PREDICATE = {'class_name': 'class_group', 'major_name': 'academic_program',
                     'college_name': 'college', 'campus_name': 'campus'}


def _scope(identity, row, sessions):
    refs = row.get('sourceSessionRefs')
    if (not isinstance(refs, list) or not 1 <= len(refs) <= 64
            or any(ref not in sessions for ref in refs)):
        raise ValueError('missing_source_session')
    marks = row.get('sourceWatermarks', {})
    return {'taskId': VERSION, 'operationId': VERSION, 'taskKind': 'extract',
            'purpose': 'memory_extraction',
            'subject': {'userId': identity.split(':')[1], 'accountGeneration': identity.rsplit(':', 1)[1]},
            'authorizedSessionRefs': refs, 'sourceWatermarks': {ref: marks.get(ref, -1) for ref in refs},
            'callBudget': {'maxCalls': 1, 'maxReferences': 64, 'maxResultBytes': 32768}}


def _spans(row, evidence, literal, *, anchor=False):
    result = []
    for ref, source in sorted(evidence.items()):
        for value, locator in _source_fields(source['event']):
            text = literal_text(value)
            if not text:
                continue
            wanted = text if anchor else literal_text(literal)
            if not wanted or text.count(wanted) != 1:
                continue
            start = text.index(wanted)
            stable = {'sessionRef': source['sessionRef'], 'sourceEventRef': ref,
                      'sourceRevisionHash': source['eventHash'], 'locator': locator,
                      'contentHash': graph_digest(value), 'span': [start, start + len(wanted)]}
            result.append({**stable, 'unit': 'unicode_codepoint',
                           'stableEvidenceKey': graph_digest(stable)})
    if not result or len(result) > 16:
        raise ValueError('literal_span_unavailable_or_limit')
    return result


def _graph(spans):
    taxonomy = taxonomy_snapshot()
    return {'taxonomyVersion': taxonomy['taxonomyVersion'], 'taxonomyHash': taxonomy['taxonomyHash'],
            'evidenceSpans': spans, 'migrationVersion': VERSION,
            'sourceSessionRefs': sorted({span['sessionRef'] for span in spans})}


def _entity_graph(identity, ref, row, spans, *, classified=False):
    graph = _graph(spans)
    graph.update(identityStatus='candidate', projectionRole='entity', candidateRef=ref,
                 classificationStatus='confirmed' if classified else 'unclassified',
                 identityKeyVersion=taxonomy_snapshot()['identityKeyVersion'],
                 candidateKey=graph_digest([VERSION, identity, ref]))
    return graph


def _semantic_type(row, evidence, rows, account_id):
    content = row['content']
    literal = content.get('value')
    for source in evidence.values():
        form = queries._structured_form(source['event'], account_id)
        if not form:
            continue
        answers = source['event']['payload']['payloadSnapshot']
        for field in form['fields']:
            value = answers.get(field['key'])
            if value == literal and field['predicate'] in TYPE_BY_PREDICATE:
                # Published field semantics, not a model-supplied label.
                if content.get('predicate') in {field['key'], field['predicate']}:
                    return TYPE_BY_PREDICATE[field['predicate']]
            parent_ref = row.get('derivedFromMemoryRef')
            parent = rows.get(parent_ref, {})
            if (field['predicate'] == 'class_name' and content.get('predicate') == 'major_name'
                    and parent.get('content', {}).get('value') == value
                    and parent.get('content', {}).get('predicate') in {field['key'], field['predicate']}
                    and parent.get('evidenceRefs') == row.get('evidenceRefs')
                    and parent.get('sourceSessionRefs') == row.get('sourceSessionRefs')
                    and verified_part(content, value)):
                return 'academic_program'
    return None


def _plan(account_id):
    tx = current_state()
    with get_connection() as connection:
        identity = subject_key('student', account_id, connection)
        prefix = f'subjects/{identity}/memories/'
        rows = {key.rsplit('/', 1)[-1]: row for key, row in tx.scan(prefix)}
        if len(rows) > 200:
            raise ValueError('migration_record_limit_200')
        sessions = _load_sessions(account_id, identity, list(rows.values()), connection)
        counts, changes = Counter(), {}
        for ref, row in rows.items():
            if not isinstance(row, dict):
                counts['invalid_record'] += 1
                continue
            if isinstance(row.get('entityGraph'), dict):
                counts['already_graph'] += 1
                continue
            if row.get('status') not in {'active', 'proposed'}:
                counts['inactive'] += 1
                continue
            content = row.get('content', {})
            if not isinstance(content, dict) or content.get('category') not in {'entity', 'fact'}:
                counts['legacy_unclassified'] += 1
                continue
            try:
                scope = _scope(identity, row, sessions)
                visible = queries.memory_record(scope, ref)
                if not visible or not visible.get('evidenceVerified'):
                    raise ValueError('unverified_memory')
                if row.get('validUntil'):
                    expiration = datetime.fromisoformat(row['validUntil'].replace('Z', '+00:00'))
                    if expiration.tzinfo is None or expiration <= datetime.now(UTC):
                        raise ValueError('expired_memory')
                evidence = queries.collect_evidence(scope, row['evidenceRefs'], row['sourceSessionRefs'],
                                                    connection=connection)
                anchor = content.get('entityType') == 'moyin_form_submission'
                spans = _spans(row, evidence, content.get('name') if content['category'] == 'entity'
                               else content.get('value'), anchor=anchor)
                new = copy.deepcopy(row)
                if content['category'] == 'entity' and not anchor:
                    # Older free-form entity types remain unclassified local candidates.
                    new['entityGraph'] = _entity_graph(identity, ref, row, spans)
                    counts['legacy_entity_candidate'] += 1
                else:
                    new['entityGraph'] = _graph(spans)
                    if anchor:
                        new['entityGraph']['projectionRole'] = 'source_anchor'
                        counts['source_anchor'] += 1
                    else:
                        counts['fact_evidence'] += 1
                if _graph_evidence(new, account_id, identity, sessions, connection=connection) is None:
                    raise ValueError('graph_evidence_rejected')
                new['version'] = int(row.get('version', 1)) + 1
                changes[prefix + ref] = {'before': row, 'after': new}
                if content['category'] != 'fact':
                    continue
                entity_type = _semantic_type(row, evidence, rows, account_id)
                if not entity_type or not isinstance(content.get('value'), str) or not content['value'].strip():
                    continue
                derived_ref = 'legacy-entity-' + graph_digest([VERSION, identity, ref])[:40]
                derived_key = prefix + derived_ref
                if tx.get(derived_key) is not None:
                    raise ValueError('derived_reference_exists')
                definition = next(item for item in taxonomy_snapshot()['entityTypes'] if item['entityType'] == entity_type)
                entity = copy.deepcopy(row)
                entity['content'] = {'category': 'entity', 'entityType': entity_type,
                                     'entityKind': definition['entityKind'], 'name': content['value'],
                                     'identifiers': {}, 'qualifiers': {}}
                validate_entity(entity['content'])
                entity['version'] = 1
                entity['migrationSourceMemoryRef'] = ref
                entity.pop('comparisonKey', None)
                entity.pop('derivedFromMemoryRef', None)
                entity['entityGraph'] = _entity_graph(identity, derived_ref, entity, spans, classified=True)
                changes[derived_key] = {'before': None, 'after': entity}
                counts['derived_semantic_entity'] += 1
            except (queries.MemoryAccessError, ValueError, TypeError, KeyError, OSError):
                # Fail closed per record. Never output source values or exception text.
                changes.pop(prefix + ref, None)
                counts['source_or_semantics_unverified'] += 1
        relations = tx.scan(f'subjects/{identity}/memoryAgent/relations/')
        counts['legacy_relations_deferred'] = sum(not isinstance(row.get('entityGraph'), dict) for _, row in relations)
        # Report actual proposed writes, including failures after initial span validation.
        for name in ('legacy_entity_candidate', 'source_anchor', 'fact_evidence', 'derived_semantic_entity'):
            counts[name] = 0
        for change in changes.values():
            row = change['after']
            if change['before'] is None:
                counts['derived_semantic_entity'] += 1
            elif row['entityGraph'].get('projectionRole') == 'source_anchor':
                counts['source_anchor'] += 1
            elif row['content']['category'] == 'entity':
                counts['legacy_entity_candidate'] += 1
            else:
                counts['fact_evidence'] += 1
        # Fence every legacy record, not just the records selected for writing.
        base = graph_digest([rows, relations, taxonomy_snapshot()['taxonomyHash']])
        plan_hash = graph_digest([VERSION, identity, base, changes])
        return identity, plan_hash, counts, changes


def _summary(plan_hash, counts, changes):
    return {'version': VERSION, 'planHash': plan_hash, 'counts': dict(counts),
            'recordsToWrite': len(changes), 'modelsCalled': 0, 'notificationsSent': 0}


@command(read_only=True)
def preview_legacy_graph(account_id: int):
    _, plan_hash, counts, changes = _plan(int(account_id))
    return _summary(plan_hash, counts, changes)


@command
def apply_legacy_graph(account_id: int, plan_hash: str):
    if not isinstance(plan_hash, str) or not re.fullmatch('[0-9a-f]{64}', plan_hash):
        raise ValueError('invalid_plan_hash')
    tx = current_state()
    identity = subject_key('student', int(account_id))
    receipt_key = f'subjects/{identity}/memoryAgent/graphMigrations/{plan_hash}'
    old = tx.get(receipt_key)
    if old is not None:
        if old.get('status') != 'applied':
            raise ValueError('migration_already_rolled_back')
        return old['summary']
    identity, fresh_hash, counts, changes = _plan(int(account_id))
    if fresh_hash != plan_hash:
        raise ValueError('migration_plan_changed_run_preview_again')
    summary = _summary(plan_hash, counts, changes)
    for key, change in changes.items():
        tx.put(key, change['after'])
    tx.put(receipt_key, {'status': 'applied', 'changes': changes, 'summary': summary,
                         'at': datetime.now(UTC).isoformat()})
    return summary


@command
def rollback_legacy_graph(account_id: int, plan_hash: str):
    identity = subject_key('student', int(account_id))
    if not isinstance(plan_hash, str) or not re.fullmatch('[0-9a-f]{64}', plan_hash):
        raise ValueError('invalid_plan_hash')
    tx = current_state()
    key = f'subjects/{identity}/memoryAgent/graphMigrations/{plan_hash}'
    receipt = tx.get(key)
    if not receipt:
        raise ValueError('migration_receipt_missing')
    if receipt['status'] == 'rolled_back':
        return {'status': 'rolled_back'}
    for target, change in receipt['changes'].items():
        if tx.get(target) != change['after']:
            raise ValueError('record_changed_since_migration_rollback_blocked')
    for target, change in receipt['changes'].items():
        if change['before'] is None:
            tx.delete(target)
        else:
            restored = copy.deepcopy(change['before'])
            restored['version'] = int(change['after'].get('version', 1)) + 1
            tx.put(target, restored)
    tx.put(key, {**receipt, 'status': 'rolled_back'})
    return {'status': 'rolled_back', 'recordsRestored': len(receipt['changes'])}
