import { describe, expect, it } from 'vitest';
import { interactionPolicy } from './interactionPolicy';

describe('automation mode execution contract', () => {
  it('changes clarification and submission policy while preserving execution and authorization', () => {
    const {
      clarification: automaticQuestions,
      submission: automaticSubmission,
      ...automatic
    } = interactionPolicy('automatic');
    const {
      clarification: guidedQuestions,
      submission: guidedSubmission,
      ...guided
    } = interactionPolicy('guided');
    expect(guided).toEqual(automatic);
    expect(guided.execution).toContain('条件已齐备时直接执行');
    expect(guidedQuestions).toContain('关键');
    expect(automaticQuestions).not.toEqual(guidedQuestions);
    expect(guidedSubmission).toContain('提交计算前');
    expect(automaticSubmission).toContain('直接提交计算');
    expect(automaticSubmission).not.toEqual(guidedSubmission);
    expect(guided.questionDiscipline).toContain('不重复问');
  });
});
