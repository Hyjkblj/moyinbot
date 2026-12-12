const IDENTIFIER = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/u;
const EVIDENCE_REF = /^[A-Za-z0-9_-]{1,128}$/u;
const ACTIONS = new Set([
    'instruction', 'submit_form', 'upload_file', 'teacher_review', 'manual_choice', 'unsupported',
]);
const PLAN_KEYS = ['schemaVersion', 'title', 'summary', 'requirements', 'questions'];
const REQUIREMENT_KEYS = [
    'id', 'actor', 'action', 'title', 'deliverable', 'submissionGroupId', 'fields', 'materials',
    'deadlineText', 'dependsOn', 'targetRequirementIds', 'branchOptions', 'evidenceRefs', 'confidence', 'question',
];
const FIELD_KEYS = ['id', 'label', 'type', 'required', 'options', 'evidenceRefs'];
const MATERIAL_KEYS = ['label', 'formats', 'evidenceRefs'];
const BRANCH_KEYS = ['id', 'label', 'targetRequirementIds', 'evidenceRefs'];
const OPTION_KEYS = ['id', 'label'];
export const workflowRequirementPlanSchema = {
    type: 'object',
    additionalProperties: false,
    required: ['schemaVersion', 'title', 'summary', 'requirements', 'questions'],
    properties: {
        schemaVersion: { const: '2.0' },
        title: { type: 'string', minLength: 1, maxLength: 120 },
        summary: { type: 'string', maxLength: 2000 },
        requirements: {
            type: 'array', minItems: 1, maxItems: 60,
            items: {
                type: 'object', additionalProperties: false, required: REQUIREMENT_KEYS,
                properties: {
                    id: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' },
                    actor: { enum: ['student', 'teacher'] },
                    action: { enum: [...ACTIONS] },
                    title: { type: 'string', minLength: 1, maxLength: 120 },
                    deliverable: { type: 'string', maxLength: 1000 },
                    submissionGroupId: { type: ['string', 'null'], pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' },
                    fields: {
                        type: 'array', maxItems: 50,
                        items: {
                            type: 'object', additionalProperties: false, required: FIELD_KEYS,
                            properties: {
                                id: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' },
                                label: { type: 'string', minLength: 1, maxLength: 120 },
                                type: { enum: ['text', 'textarea', 'radio', 'checkbox'] },
                                required: { type: 'boolean' },
                                options: {
                                    type: 'array', maxItems: 30,
                                    items: {
                                        type: 'object', additionalProperties: false, required: OPTION_KEYS,
                                        properties: {
                                            id: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' },
                                            label: { type: 'string', minLength: 1, maxLength: 120 },
                                        },
                                    },
                                },
                                evidenceRefs: { type: 'array', maxItems: 30, uniqueItems: true, items: { type: 'string', maxLength: 128 } },
                            },
                        },
                    },
                    materials: {
                        type: 'array', maxItems: 20,
                        items: {
                            type: 'object', additionalProperties: false, required: MATERIAL_KEYS,
                            properties: {
                                label: { type: 'string', minLength: 1, maxLength: 200 },
                                formats: { type: 'array', maxItems: 10, uniqueItems: true, items: { type: 'string', pattern: '^[a-z0-9]{1,12}$' } },
                                evidenceRefs: { type: 'array', maxItems: 30, uniqueItems: true, items: { type: 'string', maxLength: 128 } },
                            },
                        },
                    },
                    deadlineText: { type: ['string', 'null'], maxLength: 240 },
                    dependsOn: { type: 'array', maxItems: 60, uniqueItems: true, items: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' } },
                    targetRequirementIds: { type: 'array', maxItems: 60, uniqueItems: true, items: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' } },
                    branchOptions: {
                        type: 'array', maxItems: 12,
                        items: {
                            type: 'object', additionalProperties: false, required: BRANCH_KEYS,
                            properties: {
                                id: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' },
                                label: { type: 'string', minLength: 1, maxLength: 120 },
                                targetRequirementIds: { type: 'array', minItems: 1, maxItems: 60, uniqueItems: true, items: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,63}$' } },
                                evidenceRefs: { type: 'array', maxItems: 30, uniqueItems: true, items: { type: 'string', maxLength: 128 } },
                            },
                        },
                    },
                    evidenceRefs: { type: 'array', maxItems: 30, uniqueItems: true, items: { type: 'string', maxLength: 128 } },
                    confidence: { type: 'number', minimum: 0, maximum: 1 },
                    question: { type: ['string', 'null'], maxLength: 1000 },
                },
            },
        },
        questions: { type: 'array', maxItems: 100, items: { type: 'string', maxLength: 1000 } },
    },
};
function record(value) {
    return typeof value === 'object' && value !== null && !Array.isArray(value)
        ? value
        : null;
}
function exactKeys(value, expected) {
    const actual = Object.keys(value);
    return actual.length === expected.length && expected.every(key => Object.hasOwn(value, key));
}
function text(value, maximum, minimum = 0) {
    return typeof value === 'string' && value.length >= minimum && value.length <= maximum;
}
function meaningfulLabel(value, maximum) {
    return text(value, maximum, 1) && [...value.trim()].length >= 2;
}
function identifier(value) {
    return typeof value === 'string' && IDENTIFIER.test(value);
}
function stringList(value, maximum, itemMaximum) {
    return Array.isArray(value) && value.length <= maximum
        && value.every(item => typeof item === 'string' && item.length <= itemMaximum);
}
function referenceList(value, allowedRefs) {
    return Array.isArray(value) && value.length <= 30 && new Set(value).size === value.length
        && value.every(ref => typeof ref === 'string' && EVIDENCE_REF.test(ref) && allowedRefs.has(ref));
}
function hasValidOptions(value) {
    if (!Array.isArray(value) || value.length > 30)
        return false;
    const seen = new Set();
    return value.every(raw => {
        const option = record(raw);
        if (option === null || !exactKeys(option, OPTION_KEYS) || !identifier(option.id)
            || !meaningfulLabel(option.label, 120) || !option.label.trim() || seen.has(option.id))
            return false;
        seen.add(option.id);
        return true;
    });
}
function isField(value, allowedRefs) {
    const field = record(value);
    if (field === null || !exactKeys(field, FIELD_KEYS) || !identifier(field.id)
        || !meaningfulLabel(field.label, 120) || !field.label.trim()
        || !['text', 'textarea', 'radio', 'checkbox'].includes(String(field.type))
        || typeof field.required !== 'boolean' || !hasValidOptions(field.options)
        || !referenceList(field.evidenceRefs, allowedRefs))
        return false;
    return (field.type === 'radio' || field.type === 'checkbox') ? field.options.length >= 2 : field.options.length === 0;
}
function isMaterial(value, allowedRefs) {
    const material = record(value);
    if (material === null || !exactKeys(material, MATERIAL_KEYS) || !meaningfulLabel(material.label, 200)
        || !material.label.trim() || !Array.isArray(material.formats) || material.formats.length > 10
        || !material.formats.every(format => typeof format === 'string' && /^[a-z0-9]{1,12}$/u.test(format))
        || new Set(material.formats).size !== material.formats.length
        || !referenceList(material.evidenceRefs, allowedRefs))
        return false;
    return true;
}
function isBranchOption(value, allowedRefs) {
    const option = record(value);
    return option !== null && exactKeys(option, BRANCH_KEYS) && identifier(option.id)
        && meaningfulLabel(option.label, 120) && option.label.trim().length > 0
        && stringList(option.targetRequirementIds, 60, 64)
        && option.targetRequirementIds.every(identifier)
        && option.targetRequirementIds.length > 0
        && referenceList(option.evidenceRefs, allowedRefs);
}
function isRequirement(value, allowedRefs) {
    const requirement = record(value);
    if (requirement === null || !exactKeys(requirement, REQUIREMENT_KEYS)
        || !identifier(requirement.id) || !['student', 'teacher'].includes(String(requirement.actor))
        || typeof requirement.action !== 'string' || !ACTIONS.has(requirement.action)
        || !meaningfulLabel(requirement.title, 120) || !requirement.title.trim()
        || !text(requirement.deliverable, 1000)
        || (requirement.deadlineText !== null && !text(requirement.deadlineText, 240))
        || !stringList(requirement.dependsOn, 60, 64) || !requirement.dependsOn.every(identifier)
        || !stringList(requirement.targetRequirementIds, 60, 64) || !requirement.targetRequirementIds.every(identifier)
        || !Array.isArray(requirement.fields) || requirement.fields.length > 50
        || !requirement.fields.every(field => isField(field, allowedRefs))
        || !Array.isArray(requirement.materials) || requirement.materials.length > 20
        || !requirement.materials.every(material => isMaterial(material, allowedRefs))
        || !Array.isArray(requirement.branchOptions) || requirement.branchOptions.length > 12
        || !requirement.branchOptions.every(option => isBranchOption(option, allowedRefs))
        || !referenceList(requirement.evidenceRefs, allowedRefs)
        || typeof requirement.confidence !== 'number' || !Number.isFinite(requirement.confidence)
        || requirement.confidence < 0 || requirement.confidence > 1
        || (requirement.question !== null && !text(requirement.question, 1000)))
        return false;
    if (requirement.submissionGroupId !== null && !identifier(requirement.submissionGroupId))
        return false;
    if (requirement.action === 'submit_form') {
        return requirement.actor === 'student' && requirement.submissionGroupId !== null
            && requirement.fields.length > 0 && requirement.materials.length === 0
            && requirement.fields.every(field => field.evidenceRefs.length > 0)
            && requirement.targetRequirementIds.length === 0 && requirement.branchOptions.length === 0;
    }
    if (requirement.action === 'upload_file') {
        return requirement.actor === 'student' && requirement.submissionGroupId !== null
            && requirement.fields.length === 0 && requirement.materials.length > 0
            && requirement.materials.every(material => material.evidenceRefs.length > 0)
            && requirement.targetRequirementIds.length === 0 && requirement.branchOptions.length === 0;
    }
    if (requirement.action === 'teacher_review') {
        return requirement.actor === 'teacher' && requirement.submissionGroupId === null
            && requirement.fields.length === 0 && requirement.materials.length === 0
            && requirement.targetRequirementIds.length > 0 && requirement.branchOptions.length === 0;
    }
    if (requirement.action === 'manual_choice') {
        return requirement.actor === 'student' && requirement.submissionGroupId !== null
            && requirement.fields.length === 0 && requirement.materials.length === 0
            && requirement.targetRequirementIds.length === 0 && requirement.branchOptions.length >= 2
            && requirement.branchOptions.every(option => option.evidenceRefs.length > 0);
    }
    if (requirement.action === 'unsupported') {
        return requirement.submissionGroupId === null && requirement.fields.length === 0
            && requirement.materials.length === 0 && requirement.question !== null
            && requirement.question.trim().length > 0
            && requirement.targetRequirementIds.length === 0 && requirement.branchOptions.length === 0;
    }
    return requirement.submissionGroupId === null && requirement.fields.length === 0
        && requirement.materials.length === 0 && requirement.targetRequirementIds.length === 0
        && requirement.branchOptions.length === 0;
}
function cycleIssues(requirements) {
    const byId = new Map(requirements.map(requirement => [requirement.id, requirement]));
    const visiting = new Set();
    const visited = new Set();
    const cycles = new Set();
    function visit(id) {
        if (visiting.has(id)) {
            cycles.add(id);
            return true;
        }
        if (visited.has(id))
            return false;
        visiting.add(id);
        let containsCycle = false;
        for (const parent of byId.get(id)?.dependsOn ?? []) {
            if (visit(parent)) {
                cycles.add(id);
                containsCycle = true;
            }
        }
        visiting.delete(id);
        visited.add(id);
        return containsCycle;
    }
    for (const requirement of requirements)
        visit(requirement.id);
    return cycles.size ? [{
            code: 'dependency_cycle', path: '/requirements', requirementIds: [...cycles].sort(),
            message: '业务要求之间存在循环依赖。',
        }] : [];
}
function compatibleGroups(requirements) {
    const groups = new Map();
    for (const requirement of requirements) {
        if (requirement.submissionGroupId === null)
            continue;
        const members = groups.get(requirement.submissionGroupId) ?? [];
        members.push(requirement);
        groups.set(requirement.submissionGroupId, members);
    }
    const issues = [];
    for (const [groupId, members] of groups) {
        const dates = new Set(members.map(requirement => requirement.deadlineText).filter(Boolean));
        if (dates.size > 1) {
            issues.push({
                code: 'operation_group_deadline_conflict', path: '/requirements',
                requirementIds: members.map(requirement => requirement.id),
                message: `提交分组“${groupId}”中的截止要求不同，请区分提交机会。`,
            });
        }
        const memberIds = new Set(members.map(requirement => requirement.id));
        if (members.some(member => member.dependsOn.some(parentId => memberIds.has(parentId)))) {
            issues.push({
                code: 'submission_group_order_conflict', path: '/requirements',
                requirementIds: members.map(requirement => requirement.id),
                message: `提交分组“${groupId}”包含必须先后完成的动作，请拆分提交机会。`,
            });
        }
        const fields = new Map();
        const materials = new Map();
        for (const member of members) {
            const deliverable = member.deliverable.normalize('NFKC').trim().replace(/\s+/gu, ' ').toLocaleLowerCase();
            if (member.action === 'submit_form') {
                for (const field of member.fields) {
                    const key = field.label.normalize('NFKC').trim().replace(/\s+/gu, ' ').toLocaleLowerCase();
                    const operationKey = JSON.stringify([deliverable, key]);
                    const signature = JSON.stringify([field.type, field.required,
                        field.options.map(option => option.label.normalize('NFKC').trim().toLocaleLowerCase())]);
                    const previous = fields.get(operationKey);
                    if (previous && previous.signature !== signature) {
                        issues.push({
                            code: 'form_field_conflict', path: '/requirements',
                            requirementIds: [previous.requirementId, member.id],
                            message: `提交分组“${groupId}”中的字段“${field.label}”定义冲突。`,
                        });
                    }
                    fields.set(operationKey, { signature, requirementId: member.id });
                }
            }
            if (member.action === 'upload_file') {
                for (const material of member.materials) {
                    const key = material.label.normalize('NFKC').trim().replace(/\s+/gu, ' ').toLocaleLowerCase();
                    const operationKey = JSON.stringify([deliverable, key]);
                    const formats = JSON.stringify(material.formats);
                    const previous = materials.get(operationKey);
                    if (previous && previous.formats !== formats) {
                        issues.push({
                            code: 'material_format_conflict', path: '/requirements',
                            requirementIds: [previous.requirementId, member.id],
                            message: `提交分组“${groupId}”中的材料“${material.label}”格式要求冲突。`,
                        });
                    }
                    materials.set(operationKey, { formats, requirementId: member.id });
                }
            }
        }
    }
    return issues;
}
/** Normalize only action-shape mismatches whose intended requirements are already explicit. */
export function normalizeWorkflowRequirementPlan(raw) {
    const source = record(raw);
    if (source === null || !Array.isArray(source.requirements))
        return null;
    const plan = JSON.parse(JSON.stringify(source));
    if (!Array.isArray(plan.requirements))
        return null;
    const requirements = plan.requirements.map(record);
    if (requirements.some(item => item === null))
        return null;
    const nodes = requirements;
    plan.requirements = nodes;
    const ids = new Set(nodes.map(item => item.id).filter((id) => typeof id === 'string'));
    const additions = [];
    const nextId = (base, suffix) => {
        const prefix = base.slice(0, Math.max(1, 63 - suffix.length));
        let candidate = `${prefix}${suffix}`;
        let ordinal = 2;
        while (ids.has(candidate)) {
            const ending = `_${ordinal}${suffix}`;
            candidate = `${base.slice(0, Math.max(1, 63 - ending.length))}${ending}`;
            ordinal += 1;
        }
        ids.add(candidate);
        return candidate;
    };
    const fallbackGroup = (requirement) => {
        if (typeof requirement.submissionGroupId === 'string' && identifier(requirement.submissionGroupId)) {
            return requirement.submissionGroupId;
        }
        const id = typeof requirement.id === 'string' ? requirement.id : 'submission';
        return `sg_${id}`.slice(0, 64);
    };
    for (const requirement of nodes) {
        if (!Array.isArray(requirement.fields) || !Array.isArray(requirement.materials)
            || !Array.isArray(requirement.targetRequirementIds) || !Array.isArray(requirement.branchOptions))
            return null;
        if (requirement.action === 'instruction' && (requirement.fields.length > 0 || requirement.materials.length > 0)) {
            requirement.action = requirement.fields.length > 0 ? 'submit_form' : 'upload_file';
            requirement.actor = 'student';
            requirement.submissionGroupId = fallbackGroup(requirement);
            requirement.targetRequirementIds = [];
            requirement.branchOptions = [];
        }
        if (requirement.action === 'submit_form' && requirement.materials.length > 0) {
            const base = typeof requirement.id === 'string' ? requirement.id : 'requirement';
            const title = String(requirement.title || '表单提交');
            additions.push({
                ...requirement,
                id: nextId(base, '_files'),
                action: 'upload_file',
                title: `${title}相关材料`,
                deliverable: `随“${title}”一并提交相关材料。`,
                fields: [],
                materials: requirement.materials,
                targetRequirementIds: [],
                branchOptions: [],
            });
            requirement.materials = [];
        }
        else if (requirement.action === 'upload_file' && requirement.fields.length > 0) {
            const base = typeof requirement.id === 'string' ? requirement.id : 'requirement';
            const title = String(requirement.title || '材料提交');
            additions.push({
                ...requirement,
                id: nextId(base, '_form'),
                action: 'submit_form',
                title: `${title}信息`,
                deliverable: `填写“${title}”所需信息。`,
                fields: requirement.fields,
                materials: [],
                targetRequirementIds: [],
                branchOptions: [],
            });
            requirement.fields = [];
        }
        if (requirement.action === 'submit_form' || requirement.action === 'upload_file') {
            requirement.actor = 'student';
            requirement.submissionGroupId = fallbackGroup(requirement);
        }
    }
    nodes.push(...additions);
    const byId = new Map(nodes.map(item => [String(item.id), item]));
    for (const instruction of nodes) {
        if (!Array.isArray(instruction.targetRequirementIds))
            return null;
        const instructionTargets = instruction.targetRequirementIds;
        if (instruction.action !== 'instruction' || instructionTargets.length === 0)
            continue;
        for (const targetId of instructionTargets) {
            const target = byId.get(String(targetId));
            if (target && Array.isArray(target.dependsOn) && !target.dependsOn.includes(instruction.id)) {
                target.dependsOn.push(instruction.id);
            }
        }
        instruction.targetRequirementIds = [];
    }
    for (const review of nodes) {
        if (!Array.isArray(review.targetRequirementIds))
            return null;
        if (review.action !== 'teacher_review' || review.targetRequirementIds.length > 0)
            continue;
        const ancestors = new Set();
        const pending = Array.isArray(review.dependsOn) ? review.dependsOn.map(String) : [];
        while (pending.length > 0) {
            const id = pending.pop();
            if (ancestors.has(id))
                continue;
            ancestors.add(id);
            const ancestor = byId.get(id);
            if (ancestor && Array.isArray(ancestor.dependsOn))
                pending.push(...ancestor.dependsOn.map(String));
        }
        const uploads = new Set([...ancestors].filter(id => byId.get(id)?.action === 'upload_file'));
        for (const id of ancestors) {
            const ancestor = byId.get(id);
            if (ancestor?.action !== 'submit_form' || typeof ancestor.submissionGroupId !== 'string')
                continue;
            for (const candidate of nodes) {
                if (candidate.action === 'upload_file' && candidate.submissionGroupId === ancestor.submissionGroupId
                    && typeof candidate.id === 'string')
                    uploads.add(candidate.id);
            }
        }
        if (uploads.size > 0)
            review.targetRequirementIds = [...uploads];
    }
    return plan;
}
/** Reject malformed plans before the host compiler can use them. */
export function validateRequirementPlan(raw, allowedEvidenceRefs) {
    const plan = record(raw);
    const invalid = (code, message) => ({ status: 'invalid', issues: [{
                code, path: '/', requirementIds: [], message,
            }] });
    if (plan === null || !exactKeys(plan, PLAN_KEYS)) {
        return invalid('invalid_plan_shape', '方案顶层字段必须完整，且只能包含 schemaVersion、title、summary、requirements、questions。');
    }
    if (plan.schemaVersion !== '2.0' || !meaningfulLabel(plan.title, 120) || !plan.title.trim() || !text(plan.summary, 2000)) {
        return invalid('invalid_plan_shape', '方案版本、标题或摘要不符合长度和类型要求。');
    }
    if (!Array.isArray(plan.requirements) || plan.requirements.length < 1 || plan.requirements.length > 60) {
        return invalid('invalid_plan_requirements', '方案必须包含 1 至 60 项业务要求。');
    }
    if (!Array.isArray(plan.questions) || !stringList(plan.questions, 100, 1000)) {
        return invalid('invalid_plan_questions', 'questions 必须是最多 100 条、每条不超过 1000 字符的字符串数组。');
    }
    const shapeError = plan.requirements.map(requirement => requirementShapeError(requirement, allowedEvidenceRefs))
        .find(error => error !== null);
    if (shapeError !== undefined && shapeError !== null) {
        return { status: 'invalid', issues: [{
                    code: shapeError.code, path: '/requirements', requirementIds: [], message: shapeError.message,
                }] };
    }
    const requirements = plan.requirements;
    const ids = new Set(requirements.map(requirement => requirement.id));
    const issues = [];
    if (ids.size !== requirements.length) {
        issues.push({ code: 'duplicate_requirement_id', path: '/requirements', requirementIds: [], message: '业务要求编号重复。' });
    }
    for (const requirement of requirements) {
        if (requirement.evidenceRefs.length === 0) {
            issues.push({
                code: 'action_without_evidence', path: `/requirements/${requirement.id}/evidenceRefs`,
                requirementIds: [requirement.id], message: '业务要求缺少原文依据。',
            });
        }
        const references = [...requirement.dependsOn, ...requirement.targetRequirementIds,
            ...requirement.branchOptions.flatMap(option => option.targetRequirementIds)];
        if (references.some(reference => !ids.has(reference))) {
            issues.push({
                code: 'unknown_requirement_reference', path: `/requirements/${requirement.id}`,
                requirementIds: [requirement.id], message: '要求引用了不存在的业务要求。',
            });
        }
        if (requirement.dependsOn.includes(requirement.id)) {
            issues.push({
                code: 'self_dependency', path: `/requirements/${requirement.id}/dependsOn`,
                requirementIds: [requirement.id], message: '业务要求不能依赖自身。',
            });
        }
        if (requirement.action === 'teacher_review' && requirement.targetRequirementIds.some(target => !requirements.some(candidate => candidate.id === target && candidate.action === 'upload_file'))) {
            issues.push({
                code: 'review_target_not_upload', path: `/requirements/${requirement.id}/targetRequirementIds`,
                requirementIds: [requirement.id, ...requirement.targetRequirementIds],
                message: '发布教师人工审核只能绑定实际的文件提交要求。',
            });
        }
        if (requirement.action === 'manual_choice' && requirement.branchOptions.some(branch => branch.targetRequirementIds.some(target => !requirements.some(candidate => candidate.id === target
            && (candidate.action === 'submit_form' || candidate.action === 'upload_file'))))) {
            issues.push({
                code: 'branch_target_not_submission', path: `/requirements/${requirement.id}/branchOptions`,
                requirementIds: [requirement.id], message: '学生分支必须连接实际的表单或文件提交要求。',
            });
        }
        for (const branch of requirement.branchOptions) {
            if (new Set(branch.targetRequirementIds).size !== branch.targetRequirementIds.length
                || new Set(requirement.branchOptions.map(option => option.id)).size !== requirement.branchOptions.length) {
                issues.push({
                    code: 'duplicate_branch_target', path: `/requirements/${requirement.id}/branchOptions`,
                    requirementIds: [requirement.id], message: '分支重复连接了同一业务要求。',
                });
            }
        }
    }
    issues.push(...cycleIssues(requirements), ...compatibleGroups(requirements));
    return { status: issues.length ? 'invalid' : 'valid', issues: issues.slice(0, 100) };
}
function requirementShapeError(value, allowedRefs) {
    const requirement = record(value);
    if (requirement === null || !exactKeys(requirement, REQUIREMENT_KEYS)) {
        return { code: 'invalid_requirement_shape', message: '每项业务要求必须完整提供规定字段，且不能添加额外字段。' };
    }
    if (!identifier(requirement.id) || !['student', 'teacher'].includes(String(requirement.actor))
        || typeof requirement.action !== 'string' || !ACTIONS.has(requirement.action)) {
        return { code: 'invalid_requirement_identity', message: '业务要求的 id、actor 或 action 类型无效。' };
    }
    if (!meaningfulLabel(requirement.title, 120) || !requirement.title.trim()
        || !text(requirement.deliverable, 1000)
        || (requirement.deadlineText !== null && !text(requirement.deadlineText, 240))
        || typeof requirement.confidence !== 'number' || !Number.isFinite(requirement.confidence)
        || requirement.confidence < 0 || requirement.confidence > 1
        || (requirement.question !== null && !text(requirement.question, 1000))) {
        return { code: 'invalid_requirement_values', message: '业务要求的标题、交付物、截止文本、置信度或问题文本长度和类型无效。' };
    }
    if (!stringList(requirement.dependsOn, 60, 64) || !requirement.dependsOn.every(identifier)) {
        return { code: 'invalid_dependency_ids', message: 'dependsOn 必须是有效 requirement id 数组。' };
    }
    if (!stringList(requirement.targetRequirementIds, 60, 64) || !requirement.targetRequirementIds.every(identifier)) {
        return { code: 'invalid_target_requirement_ids', message: 'targetRequirementIds 必须是有效 requirement id 数组。' };
    }
    if (!referenceList(requirement.evidenceRefs, allowedRefs)) {
        return { code: 'invalid_evidence_references', message: 'evidenceRefs 必须逐字使用授权证据目录里的 blockId，不可使用文件名、页码或自行编造的编号。' };
    }
    if (requirement.submissionGroupId !== null && !identifier(requirement.submissionGroupId)) {
        return { code: 'invalid_submission_group_id', message: 'submissionGroupId 必须是字母开头的简短标识，且同一次提交的要求应复用同一个标识。' };
    }
    if (!Array.isArray(requirement.fields) || requirement.fields.length > 50
        || !requirement.fields.every(field => isField(field, allowedRefs))) {
        return { code: 'invalid_requirement_fields', message: '表单字段结构、字段类型、选项或字段证据引用无效。' };
    }
    if (!Array.isArray(requirement.materials) || requirement.materials.length > 20
        || !requirement.materials.every(material => isMaterial(material, allowedRefs))) {
        return { code: 'invalid_requirement_materials', message: '文件材料结构、格式或材料证据引用无效。' };
    }
    if (!Array.isArray(requirement.branchOptions) || requirement.branchOptions.length > 12
        || !requirement.branchOptions.every(option => isBranchOption(option, allowedRefs))) {
        return { code: 'invalid_requirement_branches', message: '分支选项结构、目标或分支证据引用无效。' };
    }
    const actionError = requirementActionShapeError(requirement);
    if (actionError !== null)
        return actionError;
    if (!isRequirement(value, allowedRefs)) {
        return { code: 'invalid_requirement_action_shape', message: 'actor、action、submissionGroupId、fields、materials、targetRequirementIds 与 branchOptions 的组合不符合节点动作要求。' };
    }
    return null;
}
function requirementActionShapeError(requirement) {
    const fields = requirement.fields;
    const materials = requirement.materials;
    const targets = requirement.targetRequirementIds;
    const branches = requirement.branchOptions;
    const group = requirement.submissionGroupId;
    const action = requirement.action;
    const actor = requirement.actor;
    const noExtraActions = targets.length === 0 && branches.length === 0;
    if (action === 'submit_form' && (actor !== 'student' || group === null || fields.length === 0
        || materials.length !== 0 || !noExtraActions)) {
        return { code: 'invalid_requirement_form_action', message: 'submit_form 仅用于学生提交：actor 必须为 student，submissionGroupId 必须非空，fields 至少一项，materials、targetRequirementIds、branchOptions 必须为空。' };
    }
    if (action === 'upload_file' && (actor !== 'student' || group === null || fields.length !== 0
        || materials.length === 0 || !noExtraActions)) {
        return { code: 'invalid_requirement_file_action', message: 'upload_file 仅用于学生提交：actor 必须为 student，submissionGroupId 必须非空，materials 至少一项，fields、targetRequirementIds、branchOptions 必须为空。' };
    }
    if (action === 'teacher_review' && (actor !== 'teacher' || group !== null || fields.length !== 0
        || materials.length !== 0 || targets.length === 0 || branches.length !== 0)) {
        return { code: 'invalid_requirement_review_action', message: 'teacher_review 必须使用 actor teacher、submissionGroupId null、targetRequirementIds 指向 upload_file 要求，且 fields、materials、branchOptions 为空。' };
    }
    if (action === 'manual_choice' && (actor !== 'student' || group === null || fields.length !== 0
        || materials.length !== 0 || targets.length !== 0 || branches.length < 2)) {
        return { code: 'invalid_requirement_choice_action', message: 'manual_choice 必须是学生选择：actor 为 student、submissionGroupId 非空、branchOptions 至少两项，fields、materials、targetRequirementIds 为空。' };
    }
    if (action === 'unsupported' && (group !== null || fields.length !== 0 || materials.length !== 0
        || requirement.question === null || String(requirement.question).trim().length === 0
        || targets.length !== 0 || branches.length !== 0)) {
        return { code: 'invalid_requirement_unsupported_action', message: 'unsupported 必须用 submissionGroupId null、非空 question，且不包含 fields、materials、targetRequirementIds、branchOptions。' };
    }
    if (action === 'instruction' && (group !== null || fields.length !== 0 || materials.length !== 0
        || targets.length !== 0 || branches.length !== 0)) {
        return { code: 'invalid_requirement_instruction_action', message: 'instruction 只表达说明或管理动作：submissionGroupId 必须为 null，fields、materials、targetRequirementIds、branchOptions 必须为空。' };
    }
    return null;
}
export function parseWorkflowRequirementPlan(raw, allowedEvidenceRefs) {
    if (!raw || Buffer.byteLength(raw, 'utf8') > 256 * 1024) {
        throw new TypeError('Workflow requirement plan exceeds the output limit');
    }
    let value;
    try {
        value = JSON.parse(raw);
    }
    catch (error) {
        throw new TypeError('Workflow requirement plan is not valid JSON', { cause: error });
    }
    const validation = validateRequirementPlan(value, allowedEvidenceRefs);
    if (validation.status !== 'valid')
        throw new TypeError('Workflow requirement plan failed validation');
    return value;
}
//# sourceMappingURL=requirement-plan.js.map