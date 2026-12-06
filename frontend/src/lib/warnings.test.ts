import { describe, expect, it } from 'vitest';

import { friendlyWarning, humanizeCodes } from './warnings';

describe('warning presentation', () => {
  it('humanizes parameterized warning codes while keeping their page hint', () => {
    const text = friendlyWarning('NO_TEXT_PAGE:2');

    expect(text).not.toContain('NO_TEXT_PAGE');
    expect(text).toContain('第 2 页');
  });

  it('replaces embedded warning codes without damaging surrounding prose', () => {
    const text = humanizeCodes(
      '提示：DOCX_UNSUPPORTED_OBJECT；另有 PDF_OCR_LOW_CONFIDENCE:3',
    );

    expect(text).not.toContain('DOCX_UNSUPPORTED_OBJECT');
    expect(text).not.toContain('PDF_OCR_LOW_CONFIDENCE');
    expect(text).toContain('提示：');
  });
});
