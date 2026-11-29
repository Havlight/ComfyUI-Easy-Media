import { describe, expect, it } from 'vitest'
import { prepareH3NativeEdit } from '@/hooks/use-h3-native-editing'
import {
  buildH3PlanImport,
  exportH3Plan,
  formatH3PlanTaskNumbers,
  groupH3PlanIssues,
  h3PlanMediaKey,
  h3PlanMediaRequests,
  parseH3Plan,
  type H3PlanFile,
  type H3PlanMediaRequest,
  type H3PlanMediaResult,
  type H3PlanTask,
} from '@/lib/h3-plan'
import type { MultiTrackSegment, TrackData } from '@/types/multitrack'

const prepare = (current: TrackData) => (candidate: TrackData) => prepareH3NativeEdit(current, candidate, 'MiniMax')

function clip(id: string, start: number, end: number, content: Partial<MultiTrackSegment['content']>): MultiTrackSegment {
  return { id, start_frame: start, end_frame: end, color: 'var(--primary)', content: { media_type: 'none', ...content } }
}

function project(): TrackData {
  const raw: TrackData = {
    h3_native: { version: 2 },
    total_length: 260,
    frame_rate: 24,
    tracks: [
      { id: 'tasks', name: 'Task 0', type: 'task', color: 'var(--multitrack-task-bg)', muted: false, locked: false, segments: [
        clip('t1', 0, 124, {
          task_mode: 'ref', continuity_mode: 'shot', user_prompt: '<Picture 1> waves at <Video 1>',
          images: [{ id: 'img', source_type: 'input', file_path: 'refs/alice.png', file_name: 'alice.png', muted: false }],
          videos: [{ id: 'clip', source_type: 'input', file_path: 'refs/clip.mp4', has_audio: false }],
          audios: [{ id: 'bed-slot', source_type: 'track', track_id: 'song', muted: false, fit: false }],
        }),
        clip('t2', 124, 243, {
          task_mode: 'ref', continuity_mode: 'context_drift', user_prompt: 'Keep walking',
          images: [{ id: 'prev', source_type: 'previous_frame', muted: true }],
        }),
      ] },
      { id: 'song', name: 'Audio 0', type: 'audio', color: 'var(--primary)', muted: false, locked: false, audio_locked: true,
        segments: [clip('song-1', 0, 243, { media_type: 'audio', source_type: 'input', file_path: 'song.wav' })] },
    ],
  }
  return prepareH3NativeEdit(raw, raw, 'MiniMax')
}

/** Another workflow: its own task and a video clip, no audio track. */
function otherWorkflow(): TrackData {
  const raw: TrackData = {
    h3_native: { version: 2 },
    total_length: 124,
    frame_rate: 24,
    tracks: [
      { id: 'other-tasks', name: 'Task 0', type: 'task', color: 'var(--multitrack-task-bg)', muted: false, locked: false, segments: [
        clip('x1', 0, 124, { task_mode: 'default', continuity_mode: 'shot', user_prompt: 'Other' }),
      ] },
      { id: 'other-video', name: 'Video 0', type: 'video', color: 'var(--primary)', muted: false, locked: false,
        segments: [clip('v1', 0, 48, { media_type: 'video', source_type: 'input', file_path: 'other.mp4' })] },
    ],
  }
  return prepareH3NativeEdit(raw, raw, 'MiniMax')
}

/** The server's answers: input and output files exist; local files are copied into imports; probed files last 10 s. */
function serve(requests: H3PlanMediaRequest[], missing: string[] = []): Map<string, H3PlanMediaResult> {
  return new Map(requests.map((request): [string, H3PlanMediaResult] => {
    const key = h3PlanMediaKey(request)
    const path = request.input ?? request.output ?? request.file ?? request.local ?? ''
    const probe = request.probe ? { duration: 10, ...(request.media_type === 'video' ? { has_audio: false } : {}) } : {}
    if (missing.includes(path)) return [key, { error: `${path} was not found` }]
    if (request.input) return [key, { source_type: 'input', file_path: request.input, file_name: path.split('/').pop()!, ...probe }]
    if (request.output) return [key, { source_type: 'output', file_path: request.output, file_name: path.split('/').pop()!, ...probe }]
    const name = path.split(/[\\/]/).pop()!
    return [key, { source_type: 'input', file_path: `easy_media/imports/${name}`, file_name: name, ...probe }]
  }))
}

function importPlan(current: TrackData, plan: unknown, missing: string[] = []) {
  const parsed = parseH3Plan(JSON.stringify(plan))
  expect(parsed.issues).toEqual([])
  return buildH3PlanImport(current, parsed.plan!, serve(h3PlanMediaRequests(parsed.plan!), missing), prepare(current))
}

function codes(result: ReturnType<typeof buildH3PlanImport>) {
  return result.issues.map((item) => {
    const where = item.task ?? (item.track ? `t${item.track}${item.clip ? `c${item.clip}` : ''}` : '-')
    return `${item.level}:${where}:${item.code}`
  })
}

/** What the timeline holds, without the colors and names the Editor assigns. */
function layout(data: TrackData) {
  return data.tracks.map((track) => ({
    id: track.id, type: track.type, audio_locked: track.audio_locked ?? false,
    segments: track.segments.map(({ id, start_frame, end_frame, origin_start_frame, content }) => ({ id, start_frame, end_frame, origin_start_frame, content })),
  }))
}

describe('H3 plan files', () => {
  it('exports the task track so that importing it changes nothing', () => {
    const current = project()
    const plan = exportH3Plan(current)

    expect(plan.tasks[0]).toEqual({
      id: 't1', seconds: 5.167, mode: 'ref', continuity: 'shot', prompt: '<Picture 1> waves at <Video 1>',
      images: [{ input: 'refs/alice.png' }], videos: [{ input: 'refs/clip.mp4' }],
      audios: [{ track: 'song', muted: false, fit: false }],
    })
    expect(plan.tasks[1]).toMatchObject({ continuity: 'context_drift', seam: 'clean', images: [{ previous_frame: true, muted: true }] })
    expect(plan.tracks).toEqual([
      { id: 'song', type: 'audio', audio_locked: true, clips: [{ id: 'song-1', input: 'song.wav', start: 0, end: 10.125 }] },
    ])

    const result = importPlan(current, plan)
    expect(codes(result)).toEqual([])
    expect(result.data).toEqual(current)
    expect(result.rows.map((row) => row.change)).toEqual(['unchanged', 'unchanged'])
    expect(result.trackRows.map((row) => [row.id, row.change])).toEqual([['song', 'unchanged']])
  })

  it('rebuilds the timeline in another workflow', () => {
    const source = project()
    const result = importPlan(otherWorkflow(), exportH3Plan(source))

    expect(codes(result)).toEqual(['warning:-:foreign_ids'])
    // The same plan comes back out; reference items get new ids and has_audio is probed again.
    const restored = exportH3Plan(result.data!)
    const original = exportH3Plan(source)
    expect(restored.tasks).toEqual(original.tasks)
    // The plan has no video track, so this workflow's first one stays, emptied.
    expect(restored.tracks).toEqual([{ id: 'other-video', type: 'video', clips: [] }, ...original.tracks!])
    expect(result.trackRows.map((row) => [row.type, row.change, row.clips.length])).toEqual([['video', 'modified', 0], ['audio', 'added', 1]])
  })

  it('exports Anchor settings that differ from the defaults and imports them back', () => {
    const current = project()
    current.tracks[0].segments[1].content = {
      ...current.tracks[0].segments[1].content, continuity_mode: 'context_anchor', anchor_attention: false, anchor_restart: true,
    }
    // A task that restarts the anchor exports by name; Keystone Attention does nothing on it.
    const plan = exportH3Plan(current)
    expect(plan.tasks[1]).toMatchObject({ continuity: 'context_anchor', anchor: 'restart' })
    expect(plan.tasks[1]).not.toHaveProperty('seam')
    // Context Noise applies to a restarting task too, so it goes with the restart.
    current.tracks[0].segments[1].content = { ...current.tracks[0].segments[1].content, anchor_noise: 0 }
    expect(exportH3Plan(current).tasks[1].anchor).toStrictEqual({ restart: true, noise: 0 })
    current.tracks[0].segments[1].content = { ...current.tracks[0].segments[1].content, anchor_restart: undefined }
    expect(exportH3Plan(current).tasks[1].anchor).toStrictEqual({ noise: 0, attention: false })

    plan.tasks[0] = { ...plan.tasks[0], anchor: { noise: 0.6 } }
    plan.tasks[1] = { ...plan.tasks[1], anchor: { attention: false } }
    plan.tasks.push({ seconds: 5, continuity: 'context_anchor', prompt: 'Run on', anchor: { restart: true, noise: 0.8 } })
    const result = importPlan(current, plan)
    expect(codes(result)).toEqual(['warning:1:anchor_ignored', 'warning:-:past_locked_audio', 'warning:3:timing_adjusted'])
    const [, t2, t3] = result.data!.tracks[0].segments
    // A plan's anchor sets every setting: what it leaves out goes back to the default.
    const settings = (content: typeof t2.content) => [content.anchor_noise, content.anchor_attention, content.anchor_restart]
    expect(settings(t2.content)).toEqual([undefined, false, undefined])
    expect(settings(t3.content)).toEqual([0.8, undefined, true])

    plan.tasks[1] = { ...plan.tasks[1], anchor: 'default' }
    expect(settings(importPlan(current, plan).data!.tracks[0].segments[1].content)).toEqual([undefined, undefined, undefined])
    plan.tasks[1] = { ...plan.tasks[1], anchor: 'restart' }
    expect(settings(importPlan(current, plan).data!.tracks[0].segments[1].content)).toEqual([undefined, undefined, true])
    plan.tasks[1] = { ...plan.tasks[1], anchor: { restart: true } }
    expect(settings(importPlan(current, plan).data!.tracks[0].segments[1].content)).toEqual([undefined, undefined, true])

    // An anchor takes only noise, attention and restart.
    for (const anchor of [{ late: 0.25 }, { placement: 'keystone_front' }, { noise: 0.5 }, { attention: 'on' },
      { restart: true, attention: false }, { restart: false }, 'strong']) {
      plan.tasks[1] = { ...plan.tasks[1], anchor: anchor as H3PlanTask['anchor'] }
      expect(codes(importPlan(current, plan))).toContain('error:2:invalid_anchor')
    }
  })

  it('lets a plan place whole files and move clips to a task start, and pick the Drift seam', () => {
    const current = project()
    const plan = exportH3Plan(current)
    plan.tasks[0] = { ...plan.tasks[0], seam: 'soft', ref_image_size: 'max' }
    plan.tasks[1] = { ...plan.tasks[1], seam: 'soft' }
    plan.tasks.push({ seconds: 5, continuity: 'context_drift', prompt: 'Run on' })
    plan.tracks = [
      { id: 'song', type: 'audio', audio_locked: true, clips: [{ id: 'song-1', at: 2 }] },
      { type: 'video', clips: [{ file: 'C:/clips/dance.mp4', at: 't1' }] },
    ]
    expect(h3PlanMediaRequests(plan)).toContainEqual({ media_type: 'video', file: 'C:/clips/dance.mp4', probe: true })

    const result = importPlan(current, plan)

    expect(codes(result)).toEqual(['warning:1:seam_ignored', 'warning:3:timing_adjusted'])
    const [t1, t2, t3] = result.data!.tracks[0].segments
    expect(t1.content.ref_image_size).toBe('max')
    expect([t2.content.drift_taper_floor, t3.content.drift_taper_floor]).toEqual([0.4, 0.4])
    expect(t3.content.drift_taper_steps).toBeUndefined()
    const [, song, video] = layout(result.data!)
    expect(song.segments).toMatchObject([{ id: 'song-1', start_frame: 124, end_frame: 367, origin_start_frame: undefined }])
    expect(video.segments).toEqual([{
      id: expect.any(String), start_frame: 0, end_frame: 240, origin_start_frame: undefined,
      content: {
        media_type: 'video', source_type: 'input', file_path: 'easy_media/imports/dance.mp4', file_name: 'dance.mp4',
        duration: 10, has_audio: false, muted: false, volume_db: 0, shared_reference: false,
      },
    }])
    expect(result.trackRows.map((row) => [row.type, row.change])).toEqual([['audio', 'modified'], ['video', 'added']])
  })

  it('blocks tracks and clips that cannot be placed', () => {
    const current = project()
    const plan = exportH3Plan(current)
    plan.tracks = [
      { id: 'song', type: 'audio', audio_locked: true, clips: [
        { input: 'song.wav', start: 0, end: 5 }, { input: 'line.wav', start: 4, end: 6 },
      ] },
      { type: 'audio', audio_locked: true, clips: [{ url: 'https://example.com/a.mp3', start: 0 }] },
      { type: 'video', clips: [{ id: 'nope', start: 1 }, { file: 'C:/clips/a.mp4', at: 9 }] },
      { id: 'tasks', type: 'video', clips: [] },
    ]

    const result = importPlan(current, plan)

    expect(result.data).toBeNull()
    expect(codes(result)).toEqual(expect.arrayContaining([
      'error:t1:clip_overlap', 'error:t2c1:clip_duration', 'error:-:locked_tracks',
      'error:t3c1:unknown_clip_id', 'error:t3c2:unknown_anchor', 'error:t4:track_type_changed',
    ]))
  })

  /** Tasks a (a shot, 0–90), b and c (Drift, 90–192 and 192–294) under a locked 10 s (240-frame) dance. */
  function dancePlan(at: string, clip: Record<string, unknown> = {}, firstMode = 'ref'): H3PlanFile {
    return { version: 1, tasks: [
      { id: 'a', seconds: 4, mode: firstMode, prompt: 'Walk in' },
      { id: 'b', seconds: 4, mode: 'ref', continuity: 'context_drift', prompt: 'Dance' },
      { id: 'c', seconds: 4, mode: 'ref', continuity: 'context_drift', prompt: 'Bow' },
    ], tracks: [{ type: 'video', audio_locked: true, clips: [{ file: 'C:/clips/dance.mp4', at, ...clip }] }] } as H3PlanFile
  }
  const errors = (result: ReturnType<typeof buildH3PlanImport>) => result.issues.filter((item) => item.level === 'error')

  it('ends a locked video at a task with until, so the next task can continue unlocked', () => {
    const current = project()
    const trimmed = importPlan(current, dancePlan('a', { until: 'b' }))
    expect(errors(trimmed)).toEqual([])
    expect(codes(trimmed).filter((code) => code.includes('locked'))).toEqual([])
    expect(layout(trimmed.data!)[1].segments).toMatchObject([{ start_frame: 0, end_frame: 192 }])

    // Left whole, the dance runs into task 3, which then cannot follow it to its end.
    const whole = importPlan(current, dancePlan('a'))
    expect(whole.data).toBeNull()
    expect(errors(whole)).toEqual([{ level: 'error', task: 3, code: 'locked_video_range', params: { start: 6.375, end: 12.25 } }])
  })

  it('reports locked videos the Project would refuse before anything runs', () => {
    const current = project()
    // Starting with a continuation, the dance cannot cover the context that task regenerates.
    const late = importPlan(current, dancePlan('b', { until: 'c' }))
    expect(errors(late)).toEqual([{ level: 'error', task: 2, code: 'locked_video_range', params: { start: 2.125, end: 8 } }])
    // A locked video drives a reference generation; a first-frame task cannot follow it.
    expect(codes(importPlan(current, dancePlan('a', { until: 'b' }, 'default')))).toContain('error:1:locked_video_mode')
  })

  it('records the length of a clip placed with an end, so a restored plan matches its saved results', () => {
    const plan = exportH3Plan(project())
    expect(h3PlanMediaRequests(plan)).toContainEqual({ media_type: 'audio', input: 'song.wav', probe: true })
    const restored = importPlan(otherWorkflow(), plan)
    expect(restored.data!.tracks.find((track) => track.id === 'song')!.segments[0].content.duration).toBe(10)
  })

  it('keeps a locked video sound as a reference only, and only on video tracks', () => {
    const current = project()
    const plan = dancePlan('a', { until: 'b' })
    plan.tracks![0].soundtrack = 'reference'
    const result = importPlan(current, plan)
    expect(errors(result)).toEqual([])
    expect(result.data!.tracks[1]).toMatchObject({ type: 'video', audio_locked: true, soundtrack: 'reference' })
    expect(result.trackRows[0]).toMatchObject({ type: 'video', change: 'added', soundtrack: 'reference' })

    const exported = exportH3Plan(result.data!)
    expect(exported.tracks![0]).toMatchObject({ audio_locked: true, soundtrack: 'reference' })
    const again = importPlan(result.data!, { ...exported, tracks: [{ ...exported.tracks![0], soundtrack: 'output' }] })
    expect(again.data!.tracks[1].soundtrack).toBeUndefined()
    expect(again.trackRows.map((row) => row.change)).toEqual(['modified'])

    const onAudio = exportH3Plan(current)
    onAudio.tracks![0].soundtrack = 'reference'
    expect(codes(importPlan(current, onAudio))).toContain('error:t1:invalid_soundtrack')
  })

  it('trims an existing clip with until, and never past the end of its source', () => {
    const current = project()
    const plan = exportH3Plan(current)
    plan.tracks = [{ id: 'song', type: 'audio', audio_locked: true, clips: [{ id: 'song-1', until: 't1' }] }]
    const trimmed = importPlan(current, plan)
    expect(layout(trimmed.data!)[1].segments).toMatchObject([{ id: 'song-1', start_frame: 0, end_frame: 124 }])
    expect(codes(trimmed)).toEqual(['warning:-:past_locked_audio'])

    const short = importPlan(current, dancePlan('a', { until: 'c' }))
    expect(errors(short)).toEqual([{ level: 'error', track: 1, clip: 1, code: 'clip_until_short', params: { at: 'c', end: 10 } }])
  })

  it('adds tasks from local files, snaps their timing and copies the files once', () => {
    const current = project()
    const result = importPlan(current, { version: 1, tasks: [
      ...exportH3Plan(current).tasks,
      { seconds: 5, mode: 'ref', continuity: 'context', prompt: '<Picture 2> joins <Picture 1>',
        images: ['previous_frame', 'C:/shots/bob.png'], audios: [{ file: 'D:/voice/line.wav', fit: true }] },
    ] })

    // The new task runs past the locked song, which ends with task 2.
    expect(codes(result)).toEqual(['warning:-:past_locked_audio', 'warning:3:timing_adjusted'])
    expect(result.issues[0].params).toEqual({ tasks: 15.083, end: 10.125 })
    const added = result.data!.tracks[0].segments[2]
    expect([added.start_frame, added.end_frame]).toEqual([243, 362])
    expect(added.content.images?.map((image) => image.file_path ?? image.source_type)).toEqual([
      'previous_frame', 'easy_media/imports/bob.png',
    ])
    expect(added.content.audios).toEqual([
      { id: expect.any(String), source_type: 'input', file_path: 'easy_media/imports/line.wav', file_name: 'line.wav', fit: true },
    ])
    expect(result.rows.at(-1)).toMatchObject({ change: 'added', seconds: 4.958, images: 2, audios: 1 })
  })

  it('updates listed tasks, keeps fields the file leaves out and removes tasks it omits', () => {
    const current = project()
    const result = importPlan(current, { version: 1, tasks: [{ id: 't1', prompt: 'A new line', mode: 'edit' }] })

    expect(codes(result)).toEqual([])
    const [task] = result.data!.tracks[0].segments
    expect(task.content).toMatchObject({ user_prompt: 'A new line', task_mode: 'edit' })
    expect(task.content.images).toEqual(current.tracks[0].segments[0].content.images)
    expect(result.rows.map((row) => [row.id, row.change])).toEqual([['t1', 'modified'], ['t2', 'removed']])
  })

  it('blocks the import when tasks or references cannot be used', () => {
    const current = project()
    const result = importPlan(current, { version: 1, tasks: [
      { id: 't1', mode: 'r2v' },
      { id: 't1', seconds: 5 },
      { seconds: 5, images: ['C:/missing.png'], audios: [{ track: 'nope' }], videos: [{ track: 'song' }] },
      { prompt: 'no length' },
    ] }, ['C:/missing.png'])

    expect(result.data).toBeNull()
    expect(codes(result)).toEqual(expect.arrayContaining([
      'error:1:invalid_mode', 'error:2:duplicate_id', 'error:3:file_failed', 'error:3:track_type',
      'error:4:missing_seconds',
    ]))
  })

  it('takes a plan from another workflow, skipping placeholders for tracks this timeline lacks', () => {
    const current = project()
    const result = importPlan(current, { version: 1, tasks: [
      { id: 'other-1', seconds: 5, mode: 'ref', prompt: '<Audio 1> plays, then <Audio 1> again',
        audios: [{ track: 'elsewhere' }, { track: 'song', clip: 'gone' }] },
      { id: 'other-2', seconds: 5, continuity: 'context' },
    ] })

    expect(codes(result)).toEqual([
      'warning:-:foreign_ids', 'warning:1:unknown_track', 'warning:1:unknown_clip',
      'warning:1:timing_adjusted', 'warning:1:prompt_reference', 'warning:2:timing_adjusted',
    ])
    expect(result.issues[0].params).toEqual({ count: 2 })
    expect(result.data!.tracks[0].segments[0].content.audios).toBeUndefined()
    expect(result.rows.map((row) => [row.id, row.change])).toEqual([
      ['other-1', 'added'], ['other-2', 'added'], ['t1', 'removed'], ['t2', 'removed'],
    ])

    // Once some ids match, each unknown one is named on its task.
    expect(codes(importPlan(current, { version: 1, tasks: [{ id: 't1' }, { id: 'stray', seconds: 5, continuity: 'context' }] })))
      .toContain('warning:2:new_id')
  })

  it('warns about prompt tags that name a missing reference and fields it does not know', () => {
    const current = project()
    const result = importPlan(current, { version: 1, tasks: [
      { id: 't1', prompt: '<Picture 1> sings with <Audio 3>, then <Audio 3> fades', lora: 'x' },
      { id: 't2' },
    ] })

    expect(codes(result)).toEqual(['warning:1:unknown_field', 'warning:1:prompt_reference'])
    expect(result.issues[1].params).toEqual({ tag: '<Audio 3>' })

    // Frame modes only expose active frame <Picture N> tags (skipping first frame on continuations, no media tags).
    const frameWarnings = importPlan(otherWorkflow(), { version: 1, tasks: [
      { seconds: 5, mode: 'default', prompt: '<Picture 1> to <Picture 3> with <Video 1>',
        images: [{ input: 'a.png' }, { input: 'b.png' }, { input: 'c.png' }] },
      { seconds: 5, mode: 'default', continuity: 'context_anchor', prompt: '<Picture 1> continues',
        images: [{ input: 'skipped.png' }] },
      { seconds: 5, mode: 'l2v', prompt: '<Picture 1> and <Picture 2>',
        images: [{ input: 'ignored.png' }, { input: 'tail.png' }] },
    ] })
    expect(frameWarnings.issues.filter((item) => item.code === 'prompt_reference')).toEqual([
      { level: 'warning', task: 1, code: 'prompt_reference', params: { tag: '<Picture 3>' } },
      { level: 'warning', task: 1, code: 'prompt_reference', params: { tag: '<Video 1>' } },
      { level: 'warning', task: 2, code: 'prompt_reference', params: { tag: '<Picture 1>' } },
      { level: 'warning', task: 3, code: 'prompt_reference', params: { tag: '<Picture 2>' } },
    ])
  })

  it('merges issues that say the same thing about several tasks', () => {
    const tag = (task: number, name: string) => ({ level: 'warning' as const, task, code: 'prompt_reference', params: { tag: name } })
    const groups = groupH3PlanIssues([
      { level: 'warning', code: 'foreign_ids', params: { count: 4 } },
      tag(2, '<Video 1>'), tag(1, '<Video 1>'), tag(1, '<Video 2>'), tag(3, '<Video 1>'), tag(5, '<Video 1>'),
    ])

    expect(groups.map((group) => [group.code, group.params?.tag ?? null, formatH3PlanTaskNumbers(group.tasks)])).toEqual([
      ['foreign_ids', null, ''], ['prompt_reference', '<Video 1>', '1–3, 5'], ['prompt_reference', '<Video 2>', '1'],
    ])
  })

  it('rejects files that are not version 1 plans', () => {
    expect(parseH3Plan('{').issues[0].code).toBe('invalid_json')
    expect(parseH3Plan(JSON.stringify({ version: 2, tasks: [] })).issues[0].code).toBe('invalid_version')
    expect(parseH3Plan(JSON.stringify({ version: 1 } satisfies Partial<H3PlanFile>)).issues[0].code).toBe('invalid_format')
  })
})
