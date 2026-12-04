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
            || !text(option.label, 120, 1) || !option.label.trim() || seen.has(option.id))
            return false;
        seen.add(option.id);
        return true;
    });
}
function isField(value, allowedRefs) {
    const field = record(value);
    if (field === null || !exactKeys(field, FIELD_KEYS) || !identifier(field.id)
        || !text(field.label, 120, 1) || !field.label.trim()
        || !['text', 'textarea', 'radio', 'checkbox'].includes(String(field.type))
        || typeof field.required !== 'boolean' || !hasValidOptions(field.options)
        || !referenceList(field.evidenceRefs, allowedRefs))
        return false;
    return (field.type === 'radio' || field.type === 'checkbox') ? field.options.length >= 2 : field.options.length === 0;
}
function isMaterial(value, allowedRefs) {
    const material = record(value);
    if (material === null || !exactKeys(material, MATERIAL_KEYS) || !text(material.label, 200, 1)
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
        && text(option.label, 120, 1) && option.label.trim().length > 0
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
        || !text(requirement.title, 120, 1) || !requirement.title.trim()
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
/** Reject malformed plans before the host compiler can use them. */
export function validateRequirementPlan(raw, allowedEvidenceRefs) {
    const plan = record(raw);
    if (plan === null || !exactKeys(plan, PLAN_KEYS) || plan.schemaVersion !== '2.0'
        || !text(plan.title, 120, 1) || !plan.title.trim() || !text(plan.summary, 2000)
        || !Array.isArray(plan.requirements) || plan.requirements.length < 1 || plan.requirements.length > 60
        || !Array.isArray(plan.questions) || !stringList(plan.questions, 100, 1000)
        || !plan.requirements.every(requirement => isRequirement(requirement, allowedEvidenceRefs))) {
        return { status: 'invalid', issues: [{
                    code: 'invalid_requirement_plan', path: '/', requirementIds: [],
                    message: '方案结构无效，或包含未授权的原文引用。请按方案结构重新整理。',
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