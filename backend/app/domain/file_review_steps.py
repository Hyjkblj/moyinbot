"""Ordered review steps for file and scanned-image nodes."""


IMAGE_SCRIPTS = {"ai": "image-visual-audit", "score": "image-visual-score-audit"}


def structured_steps(node):
    steps = node.get('fileReviewSteps')
    return isinstance(steps, list) and bool(steps) and isinstance(steps[0], dict)


def legacy_scan_steps(node):
    """Synthesize visual review steps for a legacy confirmation scan config."""
    if node.get('kind') != 'confirmation' or node.get('scanAuditEnabled') is not True:
        return None
    node_id = node.get('id')
    if not isinstance(node_id, str) or not node_id:
        return None
    steps = node.get('fileReviewSteps')
    if structured_steps(node) or (isinstance(steps, list) and steps):
        return None
    from app.services.audit_script_catalog import AuditScriptCatalogError, find_audit_script
    kind = 'score' if node.get('scanAuditMode') == 'score' else 'ai'
    script_id = IMAGE_SCRIPTS[kind]
    try:
        record = find_audit_script(script_id)
    except AuditScriptCatalogError:
        return None
    params = {str(item['key']): item['default'] for item in record.parameters}
    params['scoringPrompt' if kind == 'score' else 'reviewPrompt'] = str(
        node.get('scanAuditPrompt') or ''
    )
    if kind == 'score' and node.get('scanAuditThreshold') is not None:
        params['passThreshold'] = node['scanAuditThreshold']
    return [{
        'id': f'legacy-image-{node_id}', 'kind': kind,
        'auditScriptId': script_id, 'auditScriptName': record.name,
        'auditScriptType': record.language, 'auditScriptParams': params,
        'auditScriptAcceptedExtensions': list(record.accepted_extensions),
        'auditModelCardId': node.get('auditModelCardId'),
    }]


def legacy_review_steps(node):
    """Synthesize the review steps implied by legacy node-level review settings."""
    if node.get('kind') not in {'file', 'confirmation'}:
        return None
    node_id = node.get('id')
    if not isinstance(node_id, str) or not node_id:
        return None
    steps = node.get('fileReviewSteps')
    if structured_steps(node) or (isinstance(steps, list) and steps):
        return None
    if node.get('scanAuditEnabled') is True:
        return legacy_scan_steps(node)
    script_id = node.get('auditScriptId')
    if isinstance(script_id, str) and script_id:
        legacy = ['ai']
        if node.get('manualReview') is True:
            legacy.append('manual')
        return legacy
    if node.get('manualReview') is True or node.get('autoApprove') is False:
        return [{'id': f'legacy-manual-{node_id}', 'kind': 'manual'}]
    return None


def legacy_manual_steps(node):
    """Return legacy review steps when they include a manual approval stage."""
    steps = legacy_review_steps(node)
    if isinstance(steps, list) and any(step_kind(step) == 'manual' for step in steps):
        return steps
    return None


def apply_legacy_review_steps(node):
    """Return a read-only node view with synthesized legacy review steps."""
    steps = legacy_review_steps(node)
    return {**node, 'fileReviewSteps': steps} if steps else node


def apply_legacy_review_steps_to_config(config):
    """Normalize legacy manual review nodes for runtime and review consumers."""
    if not isinstance(config, dict):
        return config
    nodes = config.get('nodes')
    if not isinstance(nodes, list):
        return config
    return {**config, 'nodes': [
        apply_legacy_review_steps(node) if isinstance(node, dict) else node
        for node in nodes
    ]}


def step_kind(step):
    return step.get('kind') if isinstance(step, dict) else step


def audit_step_node(node, step):
    return {**node, **step, 'id': node['id'], 'kind': node['kind'], 'fileReviewSteps': None, '_fileReviewStep': True}


def validate_steps(node, publishable):
    steps = node.get('fileReviewSteps')
    if not isinstance(steps, list) or node.get('kind') not in {'file', 'confirmation'}:
        raise ValueError('审核步骤配置无效')
    if node['kind'] == 'confirmation' and steps and not structured_steps(node):
        raise ValueError('视觉审核步骤配置无效')
    if not structured_steps(node):
        if any(step not in ('ai', 'manual') for step in steps) or len(steps) != len(set(steps)):
            raise ValueError('旧版审核步骤配置无效')
        if publishable and 'ai' in steps and not node.get('auditScriptId'):
            raise ValueError('请为 AI 审核选择审核脚本')
        if 'ai' not in steps and node.get('auditScriptId'):
            raise ValueError('未添加 AI 审核时不能保留审核脚本')
        return
    if node.get('auditScriptId'):
        raise ValueError('多步骤审核的脚本必须配置在各步骤内')
    ids = set()
    for step in steps:
        if not isinstance(step, dict) or step.get('kind') not in ('ai', 'score', 'manual'):
            raise ValueError('审核类型无效')
        key = step.get('id')
        if not isinstance(key, str) or not key or len(key) > 80 or key in ids:
            raise ValueError('审核步骤必须具有唯一标识')
        ids.add(key)
        if step['kind'] == 'manual':
            continue
        if publishable and not step.get('auditScriptId'):
            raise ValueError('请为每个 AI 审核步骤选择审核规则')
        if node['kind'] == 'confirmation':
            if step.get('auditScriptId') != IMAGE_SCRIPTS[step['kind']]:
                raise ValueError('视觉审核步骤必须使用对应的图片审核脚本')
            params = step.get('auditScriptParams') or {}
            if step['kind'] == 'score':
                threshold = params.get('passThreshold')
                if isinstance(threshold, bool) or not isinstance(threshold, int) or not 0 <= threshold <= 100:
                    raise ValueError('视觉评分通过阈值必须是 0–100 的整数')
            continue
        if step.get('auditScriptId') in IMAGE_SCRIPTS.values():
            raise ValueError('图片视觉脚本仅用于视觉审核节点')
        if step['kind'] == 'ai' and step.get('auditScriptId') == 'document-score-audit':
            raise ValueError('请通过 AI 评分类型添加评分步骤')
        if step['kind'] == 'score':
            if step.get('auditScriptId') != 'document-score-audit':
                raise ValueError('评分步骤必须使用文档评分审核')
            params = step.get('auditScriptParams') or {}
            threshold = params.get('passThreshold')
            if isinstance(threshold, bool) or not isinstance(threshold, int) or not 0 <= threshold <= 100:
                raise ValueError('评分通过阈值必须是 0–100 的整数')


def review_config_nodes(config):
    """Flatten only for validation; these are not graph nodes or routing keys."""
    nodes = []
    for node in config.get('nodes', []):
        if structured_steps(node):
            nodes.extend(audit_step_node(node, step) for step in node['fileReviewSteps'] if step['kind'] != 'manual')
        else:
            nodes.append(node)
    return nodes


def validate_review_config_history(node):
    history = node.get('fileReviewConfigHistory', {})
    if not isinstance(history, dict) or node.get('kind') not in {'file', 'confirmation'}:
        raise ValueError('审核配置历史无效')
    for key, item in history.items():
        if not isinstance(item, dict):
            raise ValueError('审核配置历史无效')
        step, scripts, order = item.get('step'), item.get('scripts'), item.get('order')
        if (not isinstance(step, dict) or step.get('id') != key
                or not isinstance(key, str) or not key or len(key) > 80
                or step.get('kind') not in ('ai', 'score', 'manual')
                or not isinstance(scripts, dict) or type(order) is not int or order < 0):
            raise ValueError('审核配置历史无效')
        for snapshot in [step, *scripts.values()]:
            if not isinstance(snapshot, dict):
                raise ValueError('审核配置历史无效')
            params = snapshot.get('auditScriptParams', {})
            model = snapshot.get('auditModelCardId')
            if (not isinstance(params, dict)
                    or any(not isinstance(value, (str, int, float, bool)) for value in params.values())
                    or (model is not None and not isinstance(model, str))):
                raise ValueError('审核配置历史无效')
