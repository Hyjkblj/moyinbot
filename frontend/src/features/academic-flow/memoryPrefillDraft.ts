export function mergeMemoryPrefilledDraft(
  currentDraft: Record<string, unknown>,
  serverDraft: Record<string, unknown>,
  fields: { id: string; answerKey: string }[],
  memoryFieldIds: string[],
  locallyChangedAnswerKeys: ReadonlySet<string>,
): Record<string, unknown> {
  let nextDraft = currentDraft;
  for (const fieldId of memoryFieldIds) {
    const field = fields.find((candidate) => candidate.id === fieldId);
    if (!field || locallyChangedAnswerKeys.has(field.answerKey)
      || !Object.prototype.hasOwnProperty.call(serverDraft, field.answerKey)
      || Object.is(currentDraft[field.answerKey], serverDraft[field.answerKey])) continue;
    if (nextDraft === currentDraft) nextDraft = { ...currentDraft };
    nextDraft[field.answerKey] = serverDraft[field.answerKey];
  }
  return nextDraft;
}
