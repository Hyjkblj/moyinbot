import type { AnswerSheetConfig } from "../../types";
import { getVisibleAnswerSheetQuestions } from "./answerSheetConditions";

export function projectAnswerSheetAnswers(
  config: AnswerSheetConfig, answers: Record<string, unknown>,
  forms: Record<string, Record<string, unknown>> = {},
): Record<string, unknown> {
  return Object.fromEntries(getVisibleAnswerSheetQuestions(config, answers, forms)
    .filter(question => Object.prototype.hasOwnProperty.call(answers, question.id))
    .map(question => [question.id, answers[question.id]]));
}
