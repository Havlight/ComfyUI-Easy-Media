import { describe, expect, it } from 'vitest'
import en from '../../messages/en.json'
import zh from '../../messages/zh.json'
import {
  ANCHOR_NOISE_OPTIONS,
  anchorAttentionPatch,
  anchorNoisePatch,
  anchorRestartPatch,
  getAnchorAttention,
  getAnchorNoise,
  isAnchorCustomized,
  isAnchorEligible,
  normalizeAnchorContent,
} from '@/lib/h3-anchor'
import { translate } from '@/lib/i18n'
import type { MultiTrackSegmentContent } from '@/types/multitrack'

describe('Anchor continuity settings', () => {
  it('defaults to context noise 0.8 with Keystone Attention on', () => {
    expect(getAnchorNoise({})).toBe(0.8)
    expect(getAnchorNoise({ anchor_noise: 0 })).toBe(0)
    expect(getAnchorNoise({ anchor_noise: 0.5 })).toBe(0.8)
    expect(getAnchorAttention({})).toBe(true)
    expect(getAnchorAttention({ anchor_attention: false })).toBe(false)
    expect(isAnchorCustomized({})).toBe(false)
    expect(isAnchorCustomized({ anchor_restart: true })).toBe(true)
    expect(isAnchorCustomized({ anchor_noise: 0.8 })).toBe(false)
    expect(isAnchorCustomized({ anchor_noise: 1 })).toBe(true)
    expect(isAnchorCustomized({ anchor_attention: false })).toBe(true)
  })

  it('stores only values that differ from the defaults', () => {
    expect(anchorNoisePatch(0)).toStrictEqual({ anchor_noise: 0 })
    expect(anchorNoisePatch(0.8)).toStrictEqual({ anchor_noise: undefined })
    expect(anchorNoisePatch(1)).toStrictEqual({ anchor_noise: 1 })
    expect(anchorNoisePatch(0.5)).toBeNull()
    expect(anchorAttentionPatch(false)).toStrictEqual({ anchor_attention: false })
    expect(anchorAttentionPatch(true)).toStrictEqual({ anchor_attention: undefined })
    expect(anchorRestartPatch(false)).toStrictEqual({ anchor_restart: undefined })
  })

  it('applies to MiniMax Anchor continuations that sample', () => {
    const base = { format: 'MiniMax', taskMode: 'default' as const, continuityMode: 'context_anchor' as const, hasContinuityTarget: true }
    expect(isAnchorEligible(base)).toBe(true)
    expect(isAnchorEligible({ ...base, continuityMode: 'context_drift' })).toBe(false)
    expect(isAnchorEligible({ ...base, taskMode: 'passthrough' })).toBe(false)
    expect(isAnchorEligible({ ...base, hasContinuityTarget: false })).toBe(false)
    expect(isAnchorEligible({ ...base, format: 'Seedance' })).toBe(false)
  })

  it('drops defaults, invalid values and settings of other continuity modes', () => {
    const anchor: MultiTrackSegmentContent = { media_type: 'none', continuity_mode: 'context_anchor' }
    expect(normalizeAnchorContent({ ...anchor, anchor_noise: 0, anchor_attention: false }))
      .toStrictEqual({ ...anchor, anchor_noise: 0, anchor_attention: false })
    expect(normalizeAnchorContent({ ...anchor, anchor_noise: 0.8, anchor_attention: true, anchor_restart: false })).toStrictEqual(anchor)
    expect(normalizeAnchorContent({ ...anchor, anchor_noise: 0.5 })).toStrictEqual(anchor)
    expect(normalizeAnchorContent({ ...anchor, continuity_mode: 'context_drift', anchor_noise: 0 }))
      .toStrictEqual({ ...anchor, continuity_mode: 'context_drift' })
    expect(normalizeAnchorContent({ ...anchor, continuity_mode: 'context', anchor_attention: false, anchor_restart: true }))
      .toStrictEqual({ ...anchor, continuity_mode: 'context' })
    // A task that restarts the anchor has no keystone for the attention to favor.
    expect(normalizeAnchorContent({ ...anchor, anchor_noise: 0, anchor_attention: false, anchor_restart: true }))
      .toStrictEqual({ ...anchor, anchor_noise: 0, anchor_restart: true })
    expect(isAnchorCustomized({ anchor_attention: false, anchor_restart: true })).toBe(true)
  })

  it('labels every option in both locales', () => {
    const keys = [
      'anchorSettings', 'anchorNoise', 'anchorAttention', 'anchorRestart', 'continuitySettingsReset',
      ...ANCHOR_NOISE_OPTIONS.map((noise) => `anchorNoise${Math.round(noise * 100)}`),
    ]
    for (const locale of ['en', 'zh']) {
      for (const key of keys) expect(translate(locale, `multitrack.${key}`)).not.toBe(`multitrack.${key}`)
    }
    expect(Object.keys(en.multitrack).filter((key) => key.startsWith('anchor')).sort())
      .toEqual(Object.keys(zh.multitrack).filter((key) => key.startsWith('anchor')).sort())
  })
})
