import { normalizeWorkflowRequirementPlan, validateRequirementPlan, workflowRequirementPlanSchema, } from './requirement-plan.js';
const MAX_VALIDATIONS = 8;
const MAX_TOOL_ARGUMENT_BYTES = 256 * 1024;
function isRecord(value) {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}
export function registerWorkflowRequirementTools(registry, visibleEvidenceRefs) {
    let validations = 0;
    let lastValidPlan = null;
    let lastIssueCodes = [];
    registry.register({
        name: 'validate_requirement_plan',
        description: 'Validate a proposed set of source-cited atomic workflow requirements. This tool never writes a Moyin workflow.',
        parameters: {
            type: 'object',
            additionalProperties: false,
            required: ['plan'],
            properties: {
                plan: {
                    ...workflowRequirementPlanSchema,
                    description: 'Complete source-grounded RequirementPlan. Requirement dependencies must cite their evidence.',
                },
            },
        },
        parseArguments: raw => {
            if (!raw || Buffer.byteLength(raw, 'utf8') > MAX_TOOL_ARGUMENT_BYTES) {
                throw new TypeError('Requirement plan tool arguments exceed the input limit');
            }
            const input = JSON.parse(raw);
            if (!isRecord(input) || Object.keys(input).length !== 1 || !Object.hasOwn(input, 'plan')) {
                throw new TypeError('Requirement plan tool expects only the plan property');
            }
            return input.plan;
        },
        execute: (plan, scope) => {
            scope.signal.throwIfAborted();
            validations += 1;
            if (validations > MAX_VALIDATIONS) {
                return {
                    status: 'invalid',
                    issues: [{
                            code: 'validation_budget_exhausted',
                            path: '/',
                            requirementIds: [],
                            message: '方案校验次数已用完，请返回最小的有证据方案。',
                        }],
                };
            }
            const normalized = normalizeWorkflowRequirementPlan(plan);
            const candidate = normalized ?? plan;
            const validation = validateRequirementPlan(candidate, visibleEvidenceRefs);
            if (validation.status === 'valid')
                lastValidPlan = candidate;
            lastIssueCodes = [...new Set(validation.issues.map(issue => issue.code))].slice(0, 10);
            return validation;
        },
    });
    return () => ({ validations, lastValidPlan, lastIssueCodes });
}
//# sourceMappingURL=tools.js.map