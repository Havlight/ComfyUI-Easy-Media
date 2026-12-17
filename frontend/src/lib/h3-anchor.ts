import type {
  MultiTrackContinuityMode,
  MultiTrackSegmentContent,
  MultiTrackTaskMode,
} from '@/types/multitrack'

/**
 * Per-task settings of Anchor continuity (mirrors utils/h3_anchor.py), after
 * roycho87/geiru_context_suite: the task holds the first 22 of the 39 overlap frames
 * with Geiru Context Noise and draws the other 17 again. The chain's first task (or the
 * last task that restarted it) is the anchor. Its first single-frame latent (keystone) is
 * locked into each anchored task's first latent, and Geiru Keystone Attention moves
 * attention from the other held frames to it.
 *
 * Only values that differ from the defaults are stored.
 */
export const ANCHOR_CONTINUITY_MODE: MultiTrackContinuityMode = 'context_anchor'
/** Context Noise: 0 is off; 0.8 is the suite's default. */
export const ANCHOR_NOISE_OPTIONS = [0, 0.6, 0.8, 1] as const
export const ANCHOR_DEFAULT_NOISE = 0.8

export type AnchorContent = Pick<MultiTrackSegmentContent, 'anchor_noise' | 'anchor_attention' | 'anchor_restart'>

export interface AnchorEligibility {
  format?: string
  taskMode?: MultiTrackTaskMode
  continuityMode?: MultiTrackContinuityMode
  /** The task is not the first task, or a batch selection includes a later task. */
  hasContinuityTarget: boolean
}

export function normalizeAnchorNoise(value: unknown): number | undefined {
  return typeof value === 'number' && (ANCHOR_NOISE_OPTIONS as readonly number[]).includes(value) ? value : undefined
}

export function getAnchorNoise(content: AnchorContent): number {
  return normalizeAnchorNoise(content.anchor_noise) ?? ANCHOR_DEFAULT_NOISE
}

/** Keystone Attention is on unless the task turned it off. */
export function getAnchorAttention(content: AnchorContent): boolean {
  return content.anchor_attention !== false
}

export function getAnchorRestart(content: AnchorContent): boolean {
  return content.anchor_restart === true
}

/** Anchor settings apply to MiniMax Anchor continuations that sample (not passthrough). */
export function isAnchorEligible({ format, taskMode, continuityMode, hasContinuityTarget }: Readonly<AnchorEligibility>): boolean {
  return format === 'MiniMax' && taskMode !== 'passthrough' && continuityMode === ANCHOR_CONTINUITY_MODE && hasContinuityTarget
}

/** Whether any setting differs from the defaults. */
export function isAnchorCustomized(content: AnchorContent): boolean {
  const restart = getAnchorRestart(content)
  // A task that restarts the anchor has no keystone for the attention to favor.
  return getAnchorNoise(content) !== ANCHOR_DEFAULT_NOISE || restart || (!restart && !getAnchorAttention(content))
}

/**
 * Patch that removes every anchor key. Patches are merged by spreading, so the keys are
 * set to undefined here and deleted by track data normalization on commit.
 */
export function clearAnchorPatch(): AnchorContent {
  return { anchor_noise: undefined, anchor_attention: undefined, anchor_restart: undefined }
}

export function anchorNoisePatch(value: unknown): AnchorContent | null {
  const noise = normalizeAnchorNoise(value)
  if (noise === undefined) return null
  return { anchor_noise: noise === ANCHOR_DEFAULT_NOISE ? undefined : noise }
}

export function anchorAttentionPatch(attention: boolean): AnchorContent {
  return { anchor_attention: attention ? undefined : false }
}

export function anchorRestartPatch(restart: boolean): AnchorContent {
  return { anchor_restart: restart ? true : undefined }
}

/** A split task's later parts continue its first part, which alone restarts the anchor. */
export function withoutAnchorRestart(content: MultiTrackSegmentContent): MultiTrackSegmentContent {
  if (content.anchor_restart === undefined) return content
  const rest = { ...content }
  delete rest.anchor_restart
  return rest
}

/**
 * Clean anchor fields during track data normalization, after the continuity mode is
 * normalized. Non-Anchor tasks, invalid values and defaults are dropped.
 */
export function normalizeAnchorContent(content: MultiTrackSegmentContent): MultiTrackSegmentContent {
  const normalized: MultiTrackSegmentContent = { ...content }
  const isAnchor = normalized.continuity_mode === ANCHOR_CONTINUITY_MODE
  const noise = normalizeAnchorNoise(normalized.anchor_noise)
  if (!isAnchor || noise === undefined || noise === ANCHOR_DEFAULT_NOISE) delete normalized.anchor_noise
  const restart = isAnchor && normalized.anchor_restart === true
  // A task that restarts the anchor has no keystone for the attention to favor.
  if (!isAnchor || restart || normalized.anchor_attention !== false) delete normalized.anchor_attention
  if (!restart) delete normalized.anchor_restart
  return normalized
}
