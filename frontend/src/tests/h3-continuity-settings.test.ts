import { describe, expect, it } from 'vitest'
import fixtures from '../../../tests/fixtures/h3_continuity_settings.json'
import { normalizeAnchorContent } from '@/lib/h3-anchor'
import { normalizeDriftTaperContent } from '@/lib/h3-drift-taper'
import type { MultiTrackSegmentContent } from '@/types/multitrack'

/**
 * The Anchor and Drift settings cases the editor shares with the backend and the skill
 * script; tests/test_h3_continuity_settings.py runs the same cases against those.
 */
describe('Anchor and Drift settings shared with the backend', () => {
  for (const item of fixtures.cases) {
    it(`stores ${item.name} as the shared cases say`, () => {
      const base = { media_type: 'none', continuity_mode: item.mode }
      const content = { ...base, ...item.fields } as unknown as MultiTrackSegmentContent
      expect(normalizeAnchorContent(normalizeDriftTaperContent(content))).toStrictEqual({ ...base, ...item.stored })
    })
  }
})
