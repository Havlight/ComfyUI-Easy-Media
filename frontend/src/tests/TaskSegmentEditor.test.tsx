import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '@/components/ui/tooltip'
import { clearAnchorPatch } from '@/lib/h3-anchor'
import { clearDriftTaperPatch } from '@/lib/h3-drift-taper'
import { LocaleContext } from '@/lib/i18n'
import { TaskSegmentEditor } from '@/components/widgets/multitrack/TaskSegmentEditor'
import { getMediaListStoreRevision } from '@/stores/media-list-store'
import type { MultiTrack, MultiTrackSegment } from '@/types/multitrack'

vi.mock('@/components/widgets/mediaSelector/MediaSelector', () => ({
  MediaSelector: (props: {
    value: string
    allowMultipleSelection?: boolean
    maxSelectionCount?: number
    slotItems?: Array<{ value: string }>
    onChange: (value: string, source: 'input') => void
  }) => (
    <div
      data-testid="media-selector-mock"
      data-value={props.value}
      data-multiple={String(props.allowMultipleSelection)}
      data-limit={String(props.maxSelectionCount)}
      data-slot-items={props.slotItems?.map((item) => item.value).join(',') ?? ''}
    >
      <button type="button" onClick={() => props.onChange('replacement.png', 'input')}>
        choose replacement
      </button>
    </div>
  ),
}))

vi.stubGlobal('ResizeObserver', class {
  observe() {}
  unobserve() {}
  disconnect() {}
})

function activateTab(name: string) {
  const tab = screen.getByRole('tab', { name })
  fireEvent.pointerDown(tab, { button: 0, ctrlKey: false })
  fireEvent.mouseDown(tab, { button: 0, ctrlKey: false })
  fireEvent.click(tab)
}

function inputEditable(element: HTMLElement, value: string) {
  element.textContent = value
  fireEvent.input(element)
}

function taskSegment(): MultiTrackSegment {
  return {
    id: 'task-segment',
    start_frame: 0,
    end_frame: 3,
    color: 'var(--multitrack-task-bg)',
    content: {
      media_type: 'none',
      task_mode: 'default',
      user_prompt: 'Initial prompt',
      images: [
        { id: 'a', source_type: 'input', file_path: 'a.png', file_name: 'a.png' },
        { id: 'b', source_type: 'input', file_path: 'b.png', file_name: 'b.png' },
      ],
    },
  }
}

function secondTaskSegment(): MultiTrackSegment {
  return {
    ...taskSegment(),
    id: 'task-segment-2',
    start_frame: 3,
    end_frame: 6,
    content: {
      media_type: 'none',
      task_mode: 'default',
      user_prompt: 'Second prompt',
      images: [],
    },
  }
}

function driftTask(content: Partial<MultiTrackSegment['content']> = {}): MultiTrackSegment {
  const segment = secondTaskSegment()
  return {
    ...segment,
    content: { ...segment.content, continuity_mode: 'context_drift', ...content },
  }
}

function optionTexts() {
  return screen.getAllByRole('option').map((option) => option.textContent)
}

/** Open a continuity mode's settings from the button beside the continuity menu. */
function openSettings(buttonName: string) {
  fireEvent.click(screen.getByRole('button', { name: buttonName }))
}

function chooseOption(comboboxName: string, optionName: string) {
  fireEvent.click(screen.getByRole('combobox', { name: comboboxName }))
  fireEvent.click(screen.getByRole('option', { name: optionName }))
}

function videoSegment(
  startFrame: number,
  endFrame: number,
  sourceType: 'input' | 'preset' = 'input',
): MultiTrackSegment {
  return {
    id: `video-${startFrame}-${endFrame}-${sourceType}`,
    start_frame: startFrame,
    end_frame: endFrame,
    color: 'var(--multitrack-video-bg)',
    content: {
      media_type: 'video',
      source_type: sourceType,
      file_path: 'video.mp4',
    },
  }
}

function mediaTrack(type: 'audio' | 'video', segments: MultiTrackSegment[]): MultiTrack {
  return {
    id: `${type}-track`,
    name: type === 'audio' ? 'Voice track' : 'Source video track',
    type,
    color: type === 'audio' ? 'var(--multitrack-audio-bg)' : 'var(--multitrack-video-bg)',
    muted: false,
    locked: false,
    segments,
  }
}

describe('TaskSegmentEditor', () => {
  it('updates task mode and prompt text', () => {
    const onContentChange = vi.fn()
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={onContentChange} />)

    fireEvent.click(screen.getByRole('combobox', { name: 'Task mode' }))
    fireEvent.click(screen.getByRole('option', { name: 'R2V' }))
    inputEditable(screen.getByRole('textbox', { name: 'Prompt' }), 'New prompt')

    expect(onContentChange).toHaveBeenCalledWith({ task_mode: 'ref' })
    expect(onContentChange).toHaveBeenCalledWith({ user_prompt: 'New prompt' })
  })

  it('shows and stores MiniMax continuity mode from the second task onward', () => {
    const onContentChange = vi.fn()
    const first = taskSegment()
    const second = secondTaskSegment()
    const { rerender } = render(
      <TaskSegmentEditor
        segment={second}
        trackSegments={[first, second]}
        format="MiniMax"
        onContentChange={onContentChange}
      />,
    )

    const continuitySelect = screen.getByRole('combobox', { name: 'Continuity mode' })
    expect(continuitySelect.className).toContain('w-28')
    expect(screen.getByRole('combobox', { name: 'Task mode' }).className).toContain('w-24')
    fireEvent.click(continuitySelect)
    fireEvent.click(screen.getByRole('option', { name: 'Context (legacy)' }))
    expect(onContentChange).toHaveBeenCalledWith({ continuity_mode: 'context' })
    fireEvent.click(continuitySelect)
    fireEvent.click(screen.getByRole('option', { name: 'Drift Control Context' }))
    expect(onContentChange).toHaveBeenCalledWith({ continuity_mode: 'context_drift' })

    fireEvent.click(screen.getByRole('button', { name: 'Previous tail frame' }))
    expect(onContentChange).toHaveBeenCalledWith({ images: [expect.objectContaining({ source_type: 'previous_frame' })] })

    rerender(
      <TaskSegmentEditor
        segment={first}
        trackSegments={[first, second]}
        format="MiniMax"
        onContentChange={onContentChange}
      />,
    )
    expect(screen.queryByRole('combobox', { name: 'Continuity mode' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Previous tail frame' })).toBeNull()

    rerender(
      <TaskSegmentEditor
        segment={second}
        trackSegments={[first, second]}
        format="Seedance"
        onContentChange={onContentChange}
      />,
    )
    expect(screen.queryByRole('combobox', { name: 'Continuity mode' })).toBeNull()
  })

  it('shows and stores reference image size only for reference tasks', () => {
    const onContentChange = vi.fn()
    const referenceSegment = taskSegment()
    referenceSegment.content.task_mode = 'ref'
    referenceSegment.content.ref_image_size = 'max'
    const { rerender } = render(
      <TaskSegmentEditor
        segment={referenceSegment}
        format="MiniMax"
        onContentChange={onContentChange}
      />,
    )

    const sizeSelect = screen.getByRole('combobox', { name: 'Reference image size' })
    expect(sizeSelect.textContent).toContain('Max')
    fireEvent.click(sizeSelect)
    fireEvent.click(screen.getByRole('option', { name: 'Match' }))
    expect(onContentChange).toHaveBeenCalledWith({ ref_image_size: 'match' })

    rerender(
      <TaskSegmentEditor
        segment={taskSegment()}
        format="MiniMax"
        onContentChange={onContentChange}
      />,
    )
    expect(screen.queryByRole('combobox', { name: 'Reference image size' })).toBeNull()
  })

  it('synchronizes dropdown changes across selected tasks while keeping the first continuity mode as shot', () => {
    const onContentChange = vi.fn()
    const onTrackSegmentsContentChange = vi.fn()
    const first = taskSegment()
    first.content.task_mode = 'ref'
    first.content.continuity_mode = 'shot'
    const second = secondTaskSegment()
    second.content.task_mode = 'ref'
    second.content.continuity_mode = 'shot'

    render(
      <TaskSegmentEditor
        segment={first}
        trackSegments={[first, second]}
        selectedSegments={[first, second]}
        format="MiniMax"
        onContentChange={onContentChange}
        onTrackSegmentsContentChange={onTrackSegmentsContentChange}
      />,
    )

    fireEvent.click(screen.getByRole('combobox', { name: 'Continuity mode' }))
    fireEvent.click(screen.getByRole('option', { name: 'Context (legacy)' }))
    expect(onTrackSegmentsContentChange).toHaveBeenLastCalledWith([
      { segmentId: first.id, patch: { continuity_mode: 'shot' } },
      { segmentId: second.id, patch: { continuity_mode: 'context' } },
    ])

    fireEvent.click(screen.getByRole('combobox', { name: 'Reference image size' }))
    fireEvent.click(screen.getByRole('option', { name: 'Max' }))
    expect(onTrackSegmentsContentChange).toHaveBeenLastCalledWith([
      { segmentId: first.id, patch: { ref_image_size: 'max' } },
      { segmentId: second.id, patch: { ref_image_size: 'max' } },
    ])

    fireEvent.click(screen.getByRole('combobox', { name: 'Task mode' }))
    fireEvent.click(screen.getByRole('option', { name: 'VI2V' }))
    expect(onTrackSegmentsContentChange).toHaveBeenLastCalledWith([
      { segmentId: first.id, patch: { task_mode: 'edit' } },
      { segmentId: second.id, patch: { task_mode: 'edit' } },
    ])
    expect(onContentChange).not.toHaveBeenCalled()
  })

  it('shows the continuity settings button only for eligible MiniMax Drift and Anchor continuations', () => {
    const first = taskSegment()
    const props = { format: 'MiniMax', onContentChange: vi.fn() }
    const { rerender } = render(
      <TaskSegmentEditor {...props} segment={driftTask()} trackSegments={[first, driftTask()]} />,
    )

    const continuitySelect = screen.getByRole('combobox', { name: 'Continuity mode' })
    const button = screen.getByRole('button', { name: 'Drift Control settings' })
    expect(continuitySelect.compareDocumentPosition(button)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(button.compareDocumentPosition(screen.getByRole('combobox', { name: 'Task mode' })))
      .toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    // The settings stay out of the toolbar until the button opens them.
    expect(screen.queryByRole('combobox', { name: 'Seam taper steps' })).toBeNull()
    expect(screen.queryByTestId('continuity-settings-customized')).toBeNull()
    fireEvent.click(button)
    const stepsSelect = screen.getByRole('combobox', { name: 'Seam taper steps' })
    expect(stepsSelect.textContent).toContain('Taper 4 (default)')
    expect(screen.getByRole('combobox', { name: 'Seam floor weight' }).textContent).toContain('Floor 0')
    expect(screen.getByRole('combobox', { name: 'Taper stage' }).textContent).toContain('All stages')
    expect(screen.getByRole('button', { name: 'Reset to defaults' })).toHaveProperty('disabled', true)

    const untapered = driftTask({ drift_taper_steps: 0 })
    rerender(<TaskSegmentEditor {...props} segment={untapered} trackSegments={[first, untapered]} />)
    expect(screen.getByRole('combobox', { name: 'Seam taper steps' }).textContent).toContain('Taper: none')
    expect(screen.queryByRole('combobox', { name: 'Seam floor weight' })).toBeNull()
    expect(screen.queryByRole('combobox', { name: 'Taper stage' })).toBeNull()
    expect(screen.getByTestId('continuity-settings-customized')).toBeTruthy()

    const anchor = driftTask({ continuity_mode: 'context_anchor' })
    rerender(<TaskSegmentEditor {...props} segment={anchor} trackSegments={[first, anchor]} />)
    expect(screen.getByRole('button', { name: 'Anchor settings' })).toBeTruthy()

    for (const continuityMode of ['shot', 'context'] as const) {
      const segment = driftTask({ continuity_mode: continuityMode, drift_taper_steps: 2 })
      rerender(<TaskSegmentEditor {...props} segment={segment} trackSegments={[first, segment]} />)
      expect(screen.queryByRole('button', { name: /settings$/ })).toBeNull()
    }

    const firstDrift = { ...first, content: { ...first.content, continuity_mode: 'context_drift' as const } }
    rerender(<TaskSegmentEditor {...props} segment={firstDrift} trackSegments={[firstDrift, driftTask()]} />)
    expect(screen.queryByRole('button', { name: 'Drift Control settings' })).toBeNull()

    const passthrough = driftTask({ task_mode: 'passthrough' })
    rerender(<TaskSegmentEditor {...props} segment={passthrough} trackSegments={[first, passthrough]} />)
    expect(screen.queryByRole('button', { name: 'Drift Control settings' })).toBeNull()

    const seedance = driftTask()
    rerender(<TaskSegmentEditor {...props} format="Seedance" segment={seedance} trackSegments={[first, seedance]} />)
    expect(screen.queryByRole('button', { name: 'Drift Control settings' })).toBeNull()
  })

  it('stores only taper steps that differ from the default', () => {
    const onContentChange = vi.fn()
    const first = taskSegment()
    const segment = driftTask()
    const { rerender } = render(
      <TaskSegmentEditor segment={segment} trackSegments={[first, segment]} format="MiniMax" onContentChange={onContentChange} />,
    )

    openSettings('Drift Control settings')
    fireEvent.click(screen.getByRole('combobox', { name: 'Seam taper steps' }))
    expect(optionTexts()).toEqual([
      'Taper: none', 'Taper 1', 'Taper 2', 'Taper 3', 'Taper 4 (default)', 'Taper 6', 'Taper all',
    ])
    fireEvent.click(screen.getByRole('option', { name: 'Taper 3' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ drift_taper_steps: 3 })
    chooseOption('Seam taper steps', 'Taper: none')
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ drift_taper_steps: 0 })

    const tapered = driftTask({ drift_taper_steps: 3 })
    rerender(
      <TaskSegmentEditor segment={tapered} trackSegments={[first, tapered]} format="MiniMax" onContentChange={onContentChange} />,
    )
    chooseOption('Seam taper steps', 'Taper 4 (default)')
    const defaultPatch = onContentChange.mock.lastCall?.[0] as Record<string, unknown>
    expect(defaultPatch).toStrictEqual({ drift_taper_steps: undefined })
    expect(Object.keys(defaultPatch)).toEqual(['drift_taper_steps'])
  })

  it('stores the floor weight and the low-resolution-only stage, and resets them', () => {
    const onContentChange = vi.fn()
    const first = taskSegment()
    const segment = driftTask({ drift_taper_steps: 3 })
    const { rerender } = render(
      <TaskSegmentEditor segment={segment} trackSegments={[first, segment]} format="MiniMax" onContentChange={onContentChange} />,
    )

    openSettings('Drift Control settings')
    fireEvent.click(screen.getByRole('combobox', { name: 'Seam floor weight' }))
    expect(optionTexts()).toEqual([
      'Floor 0', 'Floor 0.1', 'Floor 0.2', 'Floor 0.25', 'Floor 0.3', 'Floor 0.4', 'Floor 0.5', 'Floor 0.6', 'Floor 0.7',
    ])
    expect(screen.getByRole('option', { name: 'Floor 0' }).getAttribute('data-state')).toBe('checked')
    fireEvent.click(screen.getByRole('option', { name: 'Floor 0.25' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ drift_taper_floor: 0.25 })
    chooseOption('Taper stage', 'Low-res only')
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ drift_taper_low_only: true })

    const custom = driftTask({ drift_taper_steps: 3, drift_taper_floor: 0.15, drift_taper_low_only: true })
    rerender(
      <TaskSegmentEditor segment={custom} trackSegments={[first, custom]} format="MiniMax" onContentChange={onContentChange} />,
    )
    expect(screen.getByRole('combobox', { name: 'Taper stage' }).textContent).toContain('Low-res only')
    fireEvent.click(screen.getByRole('combobox', { name: 'Seam floor weight' }))
    expect(optionTexts()).toContain('Floor 0.15')
    expect(screen.getByRole('option', { name: 'Floor 0.15' }).getAttribute('data-state')).toBe('checked')
    fireEvent.click(screen.getByRole('option', { name: 'Floor 0' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ drift_taper_floor: undefined })
    chooseOption('Taper stage', 'All stages')
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ drift_taper_low_only: undefined })
    fireEvent.click(screen.getByRole('button', { name: 'Reset to defaults' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual(clearDriftTaperPatch())
  })

  it('stores Anchor settings that differ from the defaults and hides Keystone Attention on a task that restarts the anchor', () => {
    const onContentChange = vi.fn()
    const first = taskSegment()
    const anchor = (content: Partial<MultiTrackSegment['content']> = {}) => driftTask({ continuity_mode: 'context_anchor', ...content })
    const { rerender } = render(
      <TaskSegmentEditor segment={anchor()} trackSegments={[first, anchor()]} format="MiniMax" onContentChange={onContentChange} />,
    )

    openSettings('Anchor settings')
    expect(screen.getByRole('combobox', { name: 'Context noise' }).textContent).toContain('0.8 (default)')
    fireEvent.click(screen.getByRole('combobox', { name: 'Context noise' }))
    expect(optionTexts()).toEqual(['Off', '0.6', '0.8 (default)', '1'])
    fireEvent.click(screen.getByRole('option', { name: 'Off' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ anchor_noise: 0 })
    const attention = screen.getByRole('checkbox', { name: 'Keystone attention' })
    expect(attention.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(attention)
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ anchor_attention: false })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Start a new anchor here' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ anchor_restart: true })

    const off = anchor({ anchor_attention: false })
    rerender(
      <TaskSegmentEditor segment={off} trackSegments={[first, off]} format="MiniMax" onContentChange={onContentChange} />,
    )
    expect(screen.getByTestId('continuity-settings-customized')).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Keystone attention' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ anchor_attention: undefined })
    const custom = anchor({ anchor_restart: true })
    rerender(
      <TaskSegmentEditor segment={custom} trackSegments={[first, custom]} format="MiniMax" onContentChange={onContentChange} />,
    )
    expect(screen.queryByRole('checkbox', { name: 'Keystone attention' })).toBeNull()
    expect(screen.getByTestId('continuity-settings-customized')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Reset to defaults' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual(clearAnchorPatch())
  })

  it('restarts the anchor on the edited task alone, and resets every selected task', () => {
    const onContentChange = vi.fn()
    const onTrackSegmentsContentChange = vi.fn()
    const first = taskSegment()
    const anchor = driftTask({ continuity_mode: 'context_anchor' })
    const other = { ...driftTask({ continuity_mode: 'context_anchor', anchor_noise: 0.6 }), id: 'third' }
    render(
      <TaskSegmentEditor segment={anchor} trackSegments={[first, anchor, other]} selectedSegments={[anchor, other]}
        format="MiniMax" onContentChange={onContentChange} onTrackSegmentsContentChange={onTrackSegmentsContentChange} />,
    )

    // The other selected task differs from the defaults, so the mark shows and Reset works.
    expect(screen.getByTestId('continuity-settings-customized')).toBeTruthy()
    openSettings('Anchor settings')
    expect(screen.getByRole('dialog', { name: 'Anchor settings' })).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Start a new anchor here' }))
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ anchor_restart: true })
    expect(onTrackSegmentsContentChange).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Reset to defaults' }))
    expect(onTrackSegmentsContentChange.mock.lastCall?.[0]).toStrictEqual([
      { segmentId: anchor.id, patch: clearAnchorPatch() }, { segmentId: other.id, patch: clearAnchorPatch() },
    ])
  })

  it('clears taper settings when continuity leaves Drift', () => {
    const onContentChange = vi.fn()
    const first = taskSegment()
    const segment = driftTask({ drift_taper_steps: 3, drift_taper_floor: 0.25 })
    const { rerender } = render(
      <TaskSegmentEditor segment={segment} trackSegments={[first, segment]} format="MiniMax" onContentChange={onContentChange} />,
    )

    chooseOption('Continuity mode', 'Context (legacy)')
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({
      continuity_mode: 'context', ...clearDriftTaperPatch(), ...clearAnchorPatch(),
    })

    const context = driftTask({ continuity_mode: 'context' })
    rerender(
      <TaskSegmentEditor segment={context} trackSegments={[first, context]} format="MiniMax" onContentChange={onContentChange} />,
    )
    chooseOption('Continuity mode', 'Drift Control Context')
    expect(onContentChange.mock.lastCall?.[0]).toStrictEqual({ continuity_mode: 'context_drift', ...clearAnchorPatch() })
  })

  it('applies taper changes to every selected task and strips taper keys from the forced first continuity', () => {
    const onContentChange = vi.fn()
    const onTrackSegmentsContentChange = vi.fn()
    const first = taskSegment()
    first.content.continuity_mode = 'shot'
    const context = driftTask({ continuity_mode: 'context' })
    const props = { format: 'MiniMax', onContentChange, onTrackSegmentsContentChange }
    const { rerender } = render(
      <TaskSegmentEditor {...props} segment={context} trackSegments={[first, context]} selectedSegments={[first, context]} />,
    )

    chooseOption('Continuity mode', 'Drift Control Context')
    expect(onTrackSegmentsContentChange.mock.lastCall?.[0]).toStrictEqual([
      { segmentId: first.id, patch: { continuity_mode: 'shot', ...clearDriftTaperPatch(), ...clearAnchorPatch() } },
      { segmentId: context.id, patch: { continuity_mode: 'context_drift', ...clearAnchorPatch() } },
    ])

    const drift = driftTask()
    rerender(
      <TaskSegmentEditor {...props} segment={drift} trackSegments={[first, drift]} selectedSegments={[first, drift]} />,
    )
    openSettings('Drift Control settings')
    chooseOption('Seam taper steps', 'Taper 3')
    expect(onTrackSegmentsContentChange.mock.lastCall?.[0]).toStrictEqual([
      { segmentId: first.id, patch: { drift_taper_steps: 3 } },
      { segmentId: drift.id, patch: { drift_taper_steps: 3 } },
    ])
    chooseOption('Seam floor weight', 'Floor 0.5')
    expect(onTrackSegmentsContentChange.mock.lastCall?.[0]).toStrictEqual([
      { segmentId: first.id, patch: { drift_taper_floor: 0.5 } },
      { segmentId: drift.id, patch: { drift_taper_floor: 0.5 } },
    ])
    expect(onContentChange).not.toHaveBeenCalled()
  })

  it('uses locale messages for the continuity settings', () => {
    const first = taskSegment()
    const segment = driftTask({ drift_taper_steps: 3, drift_taper_floor: 0.25 })
    render(
      <LocaleContext.Provider value="zh">
        <TaskSegmentEditor segment={segment} trackSegments={[first, segment]} format="MiniMax" onContentChange={vi.fn()} />
      </LocaleContext.Provider>,
    )

    openSettings('漂移控制设置')
    expect(screen.getByRole('combobox', { name: '接缝渐变步数' }).textContent).toContain('渐变 3 步')
    expect(screen.getByRole('combobox', { name: '接缝最低权重' }).textContent).toContain('权重 0.25')
    expect(screen.getByRole('combobox', { name: '渐变阶段' }).textContent).toContain('全部阶段')
  })

  it('stores the A/B prompt selection, edits B independently, and shows its tooltip on hover', async () => {
    const onContentChange = vi.fn()
    const initialSegment = taskSegment()
    const { rerender } = render(
      <TooltipProvider delayDuration={0}>
        <TaskSegmentEditor segment={initialSegment} onContentChange={onContentChange} />
      </TooltipProvider>,
    )

    const tooltipText = 'New: The user prompt output follows your A/B selection (select A to output A, select B to output B). Use A/B to compare prompts, or to preserve both the original and reverse-engineered prompts.'
    const tooltipTrigger = screen.getByLabelText(tooltipText)
    fireEvent.pointerMove(tooltipTrigger, { pointerType: 'mouse' })
    expect((await screen.findByRole('tooltip')).textContent).toBe(tooltipText)
    fireEvent.pointerLeave(tooltipTrigger, { pointerType: 'mouse' })
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull())

    activateTab('B')
    expect(onContentChange).toHaveBeenCalledWith({ user_prompt_variant: 'b' })

    const bSegment = taskSegment()
    bSegment.content.user_prompt_b = 'Reverse-engineered prompt'
    bSegment.content.user_prompt_variant = 'b'
    rerender(
      <TooltipProvider delayDuration={0}>
        <TaskSegmentEditor segment={bSegment} onContentChange={onContentChange} />
      </TooltipProvider>,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' }) as HTMLElement
    expect(prompt.textContent).toBe('Reverse-engineered prompt')
    inputEditable(prompt, 'Updated B prompt')
    expect(onContentChange).toHaveBeenCalledWith({ user_prompt_b: 'Updated B prompt' })
    expect(bSegment.content.user_prompt).toBe('Initial prompt')
  })

  it('offers last-frame mode after edit', () => {
    const onContentChange = vi.fn()
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={onContentChange} />)

    fireEvent.click(screen.getByRole('combobox'))
    const options = screen.getAllByRole('option').map((option) => option.textContent)

    expect(options).toEqual([
      'FL2V',
      'R2V',
      'VI2V',
      'L2V',
    ])
    fireEvent.click(screen.getByRole('option', { name: 'L2V' }))
    expect(onContentChange).toHaveBeenCalledWith({ task_mode: 'l2v' })
  })

  it('offers passthrough and hides its unused continuity selector', () => {
    const onContentChange = vi.fn()
    const first = taskSegment()
    const second = secondTaskSegment()
    second.content.task_mode = 'passthrough'
    render(
      <TaskSegmentEditor
        segment={second}
        trackSegments={[first, second]}
        format="MiniMax"
        onContentChange={onContentChange}
      />,
    )
    expect(screen.queryByRole('combobox', { name: 'Continuity mode' })).toBeNull()
    fireEvent.click(screen.getByRole('combobox', { name: 'Task mode' }))
    expect(screen.getByRole('option', { name: 'Passthrough' })).not.toBeNull()
  })

  it.each([
    [0, 'T2V'],
    [1, 'I2V'],
    [2, 'FL2V'],
    [3, 'FMLF2V'],
  ])('shows the default task type for %i task images', (imageCount, expectedLabel) => {
    const segment = taskSegment()
    segment.content.images = Array.from({ length: imageCount }, (_, index) => ({
      id: `image-${index}`,
      source_type: 'input' as const,
      file_path: `image-${index}.png`,
    }))

    render(<TaskSegmentEditor segment={segment} onContentChange={vi.fn()} />)

    expect(screen.getByRole('combobox', { name: 'Task mode' }).textContent).toContain(expectedLabel)
  })

  it('keeps task prompt wheel scrolling inside the editor', () => {
    const onCanvasWheel = vi.fn()
    render(
      <div
        onWheelCapture={(event) => {
          const target = event.target as HTMLElement
          const captureElement = target.closest('[data-capture-wheel="true"]')
          if (!captureElement?.contains(document.activeElement)) onCanvasWheel()
        }}
      >
        <TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />
      </div>,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    prompt.focus()
    const keepsNativeScroll = fireEvent.wheel(prompt, { deltaY: 100 })

    expect(keepsNativeScroll).toBe(true)
    expect(onCanvasWheel).not.toHaveBeenCalled()
  })

  it('uses rv2v for reference mode when a non-preset video overlaps the task range', () => {
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        videoSegments={[videoSegment(2, 5)]}
        onContentChange={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('combobox'))

    expect(screen.getByRole('option', { name: 'RV2V' })).not.toBeNull()
  })

  it('uses rv2v for reference mode with preset video', () => {
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        videoSegments={[videoSegment(2, 5, 'preset')]}
        onContentChange={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('combobox'))

    expect(screen.getByRole('option', { name: 'RV2V' })).not.toBeNull()
  })

  it.each([
    ['video ending at the task start', videoSegment(-2, 0)],
    ['video starting at the task end', videoSegment(3, 5)],
  ])('uses r2v for reference mode with %s', (_caseName, video) => {
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        videoSegments={[video]}
        onContentChange={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('combobox'))

    expect(screen.getByRole('option', { name: 'R2V' })).not.toBeNull()
  })

  it('uploads dropped image files and appends them to task images', async () => {
    const onContentChange = vi.fn()
    const initialCacheRevision = getMediaListStoreRevision()
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ name: 'first.png', subfolder: 'uploads' }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ name: 'second.png', subfolder: '' }) })
    vi.stubGlobal('fetch', fetchMock)
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={onContentChange} />)

    fireEvent.drop(screen.getByTestId('task-image-drop-zone'), {
      dataTransfer: {
        files: [
          new File(['first'], 'first.png', { type: 'image/png' }),
          new File(['second'], 'second.png', { type: 'image/png' }),
        ],
        types: ['Files'],
      },
    })

    await waitFor(() => {
      expect(onContentChange).toHaveBeenLastCalledWith({
        images: [
          expect.objectContaining({ file_name: 'a.png' }),
          expect.objectContaining({ file_name: 'b.png' }),
          expect.objectContaining({ file_path: 'uploads/first.png', file_name: 'first.png' }),
          expect.objectContaining({ file_path: 'second.png', file_name: 'second.png' }),
        ],
      })
    })
    expect(getMediaListStoreRevision()).toBe(initialCacheRevision + 1)
  })

  it('highlights the image picker while image files are dragged over it', () => {
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    const dropZone = screen.getByTestId('task-image-drop-zone')
    fireEvent.dragEnter(dropZone, {
      dataTransfer: {
        files: [new File(['first'], 'first.png', { type: 'image/png' })],
        types: ['Files'],
      },
    })

    expect(dropZone.className).toContain('border-primary')

    fireEvent.dragLeave(dropZone, { relatedTarget: document.body })

    expect(dropZone.className).not.toContain('border-primary')
  })

  it('previews and deletes images from the image grid actions', () => {
    const onContentChange = vi.fn()
    const onOpenImagePreview = vi.fn()
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        onContentChange={onContentChange}
        onOpenImagePreview={onOpenImagePreview}
      />,
    )

    expect(screen.getByTestId('task-image-a').className).toContain('bg-black')
    expect(screen.getByTestId('task-image-a').className).toContain('group/task-image')
    const firstImage = screen.getByAltText('a.png')
    expect(firstImage.className).toContain('absolute')
    expect(firstImage.className).toContain('inset-0')
    expect(firstImage.className).toContain('h-full')
    expect(firstImage.className).toContain('w-full')
    expect(firstImage.className).toContain('object-contain')
    expect(screen.getByTestId('task-image-actions-a').className).toContain('opacity-0')
    expect(screen.getByTestId('task-image-actions-a').className).toContain('group-hover/task-image:opacity-100')
    expect(screen.getByTestId('task-image-actions-a').className).toContain('flex')
    expect(screen.getByTestId('task-image-actions-a').className).toContain('right-0')
    expect(screen.getByTestId('task-image-actions-a').className).toContain('top-1')
    expect(screen.getByTestId('task-image-overlay-a').className).toContain('bg-black/30')
    expect(screen.getByTestId('task-image-index-a').textContent).toBe('0')
    expect(screen.getByTestId('task-image-index-a').className).toContain('bottom-0')
    expect(screen.getByTestId('task-image-index-b').textContent).toBe('1')
    expect(screen.getAllByRole('button', { name: 'Preview image' })[0].className).toContain('cursor-pointer')
    expect(screen.getAllByRole('button', { name: 'Preview image' })).toHaveLength(2)
    expect(screen.queryByRole('button', { name: '720° panorama preview' })).toBeNull()
    expect(screen.getAllByRole('button', { name: 'Delete image' })[0].className).toContain('cursor-pointer')
    expect(screen.getAllByRole('button', { name: 'Delete image' })[0].className).toContain('text-destructive')
    const previewButton = screen.getAllByRole('button', { name: 'Preview image' })[0]
    expect(previewButton.querySelector('.lucide-eye')).not.toBeNull()

    fireEvent.click(previewButton)
    expect(onOpenImagePreview).toHaveBeenCalledWith('a')
    expect(screen.queryByTestId('media-selector-mock')).toBeNull()

    fireEvent.click(screen.getAllByRole('button', { name: 'Delete image' })[0])
    expect(onContentChange).toHaveBeenCalledWith({
      images: [expect.objectContaining({ id: 'b' })],
    })
    expect(screen.queryByTestId('media-selector-mock')).toBeNull()
  })

  it('labels slot image placeholders with their slot number', () => {
    const segment = taskSegment()
    segment.content.images = [{
      id: 'slot-image',
      source_type: 'slot',
      slot_name: 'image2',
      file_name: 'image2',
    }]

    render(<TaskSegmentEditor segment={segment} onContentChange={vi.fn()} />)

    expect(screen.getByTestId('task-image-slot-image').textContent).toContain('Image 2')
  })

  it('shares an image across tasks before each task local images', () => {
    const first = taskSegment()
    first.content.images = [
      { id: 'local-a', source_type: 'input', file_path: 'local-a.png' },
      { id: 'shared', source_type: 'input', file_path: 'shared.png' },
    ]
    const second = secondTaskSegment()
    second.content.images = [
      { id: 'same-path', source_type: 'input', file_path: 'shared.png' },
      { id: 'local-b', source_type: 'input', file_path: 'local-b.png' },
    ]
    const onTrackSegmentsContentChange = vi.fn()

    render(
      <TaskSegmentEditor
        segment={first}
        trackSegments={[first, second]}
        onContentChange={vi.fn()}
        onTrackSegmentsContentChange={onTrackSegmentsContentChange}
      />,
    )
    fireEvent.click(screen.getByTestId('task-image-shared-shared'))

    expect(onTrackSegmentsContentChange).toHaveBeenCalledWith([
      {
        segmentId: first.id,
        patch: { images: [
          expect.objectContaining({ id: 'shared', shared_reference: true }),
          expect.objectContaining({ id: 'local-a' }),
        ] },
      },
      {
        segmentId: second.id,
        patch: { images: [
          expect.objectContaining({ id: 'same-path', shared_reference: true }),
          expect.objectContaining({ id: 'local-b' }),
        ] },
      },
    ])
  })

  it('reselects an image in place and opens the chosen image first without batch controls', () => {
    const onContentChange = vi.fn()
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={onContentChange} />)

    fireEvent.click(screen.getByTestId('task-image-a'))

    const selector = screen.getByTestId('media-selector-mock')
    expect(selector.dataset.value).toBe('a.png')
    expect(selector.dataset.multiple).toBe('false')
    expect(selector.dataset.limit).toBe('1')

    fireEvent.click(screen.getByRole('button', { name: 'choose replacement' }))
    expect(onContentChange).toHaveBeenLastCalledWith({
      images: [
        expect.objectContaining({ id: 'a', file_path: 'replacement.png' }),
        expect.objectContaining({ id: 'b', file_path: 'b.png' }),
      ],
    })
  })

  it('passes the remaining image capacity to the add-image selector', () => {
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: 'Select image' }))

    const selector = screen.getByTestId('media-selector-mock')
    expect(selector.dataset.value).toBe('')
    expect(selector.dataset.multiple).toBe('true')
    expect(selector.dataset.limit).toBe('7')
  })

  it('supports one-based image item numbering', () => {
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        imageIndexOffset={1}
        onContentChange={vi.fn()}
      />,
    )

    expect(screen.getByTestId('task-image-index-a').textContent).toBe('1')
    expect(screen.getByTestId('task-image-index-b').textContent).toBe('2')
  })

  it('confirms before applying the selected prompt to both variants of every task segment', () => {
    const first = taskSegment()
    first.content.user_prompt = 'Prompt A'
    first.content.user_prompt_b = 'Selected prompt B'
    first.content.user_prompt_variant = 'b'
    const second = secondTaskSegment()
    second.content.user_prompt = 'Existing A'
    second.content.user_prompt_b = 'Existing B'
    const onTrackSegmentsContentChange = vi.fn()

    render(
      <TaskSegmentEditor
        segment={first}
        trackSegments={[first, second]}
        onContentChange={vi.fn()}
        onTrackSegmentsContentChange={onTrackSegmentsContentChange}
      />,
    )

    const applyButton = screen.getByRole('button', { name: 'Apply to all' })
    expect(applyButton.className).toContain('text-highlight')
    expect(applyButton.className).toContain('hover:bg-highlight/10')
    fireEvent.click(applyButton)

    expect(screen.getByRole('heading', { name: 'Apply this prompt to every segment?' })).not.toBeNull()
    expect(screen.getByText(/replace both prompt A and prompt B/)).not.toBeNull()
    expect(onTrackSegmentsContentChange).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Replace all' }))
    expect(onTrackSegmentsContentChange).toHaveBeenCalledWith([
      {
        segmentId: first.id,
        patch: { user_prompt: 'Selected prompt B', user_prompt_b: 'Selected prompt B' },
      },
      {
        segmentId: second.id,
        patch: { user_prompt: 'Selected prompt B', user_prompt_b: 'Selected prompt B' },
      },
    ])
  })

  it('bypasses an image, removes its sequence number, and renumbers active images', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.images![0].muted = true
    render(
      <TooltipProvider>
        <TaskSegmentEditor
          segment={segment}
          imageIndexOffset={1}
          onContentChange={onContentChange}
        />
      </TooltipProvider>,
    )

    expect(screen.queryByTestId('task-image-index-a')).toBeNull()
    expect(screen.getByTestId('task-image-index-b').textContent).toBe('1')
    expect(screen.getAllByRole('button', { name: 'Preview image' })).toHaveLength(2)
    expect(screen.getAllByRole('button', { name: 'Delete image' })).toHaveLength(2)

    fireEvent.click(screen.getByTestId('task-image-muted-a'))
    expect(onContentChange).toHaveBeenCalledWith({
      images: [
        expect.objectContaining({ id: 'a', muted: false }),
        expect.objectContaining({ id: 'b' }),
      ],
    })
  })

  it('keeps the image grid responsive inside resizable image and prompt panels', () => {
    const nodePointerDown = vi.fn()
    document.body.addEventListener('pointerdown', nodePointerDown)
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    const dropZone = screen.getByTestId('task-image-drop-zone')
    const grid = screen.getByTestId('task-image-grid')
    expect(dropZone.closest('.task-segment-editor')).not.toBeNull()
    expect(dropZone.className).toContain('w-full')
    expect(grid.className).toContain('grid-cols-2')
    expect(screen.getByTestId('task-image-a').className).toContain('w-full')
    expect(screen.getByTestId('task-image-a').className).toContain('self-start')
    expect(screen.getByRole('button', { name: 'Select image' }).className).toContain('w-full')
    expect(screen.getByRole('button', { name: 'Select image' }).className).toContain('self-start')
    expect(screen.getByTestId('task-prompt-panel').className).toContain('min-w-0')
    const separator = screen.getByRole('separator', { name: 'Resize image and prompt panels' })
    fireEvent.pointerDown(separator, { button: 0, clientX: 320 })
    expect(nodePointerDown).not.toHaveBeenCalled()
    document.body.removeEventListener('pointerdown', nodePointerDown)
    expect(screen.getByTestId('task-images-resizable-panel')).not.toBeNull()
    expect(screen.getByTestId('task-prompt-resizable-panel')).not.toBeNull()
  })

  it('resizes panels through the local pointer-capture path used by Nodes 2.0', async () => {
    const offsetWidth = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(400)
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    const separator = screen.getByRole('separator', { name: 'Resize image and prompt panels' })
    const group = separator.parentElement
    if (!group) throw new Error('Expected resizable panel group')
    vi.spyOn(group, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      top: 0,
      right: 800,
      bottom: 400,
      left: 0,
      width: 800,
      height: 400,
      toJSON: () => ({}),
    })

    const dispatchPointer = (type: string, clientX: number, buttons: number) => {
      const event = new Event(type, { bubbles: true, cancelable: true })
      Object.defineProperties(event, {
        button: { value: 0 },
        buttons: { value: buttons },
        clientX: { value: clientX },
        pointerId: { value: 7 },
      })
      fireEvent(separator, event)
    }
    const initialSize = separator.getAttribute('aria-valuenow')
    dispatchPointer('pointerdown', 320, 1)
    dispatchPointer('pointermove', 400, 1)

    await waitFor(() => {
      expect(separator.getAttribute('aria-valuenow')).not.toBe(initialSize)
    })
    dispatchPointer('pointerup', 400, 0)
    offsetWidth.mockRestore()
  })

  it('renders saved panorama framing without showing a panorama action icon', () => {
    const segment = taskSegment()
    segment.content.images![0].panorama_view = {
      version: 1,
      projection: 'equirectangular',
      yaw: 20,
      pitch: 5,
      hfov: 75,
      aspect_ratio: 1.5,
    }
    render(<TaskSegmentEditor segment={segment} onContentChange={vi.fn()} />)

    expect(screen.queryByRole('button', { name: '720° panorama preview' })).toBeNull()
    expect(screen.getAllByRole('button', { name: 'Preview image' })).toHaveLength(2)
    expect(screen.getByTestId('task-image-grid').className).toContain('w-full')
    expect(screen.getByTestId('panorama-image-preview-a').className).toContain('absolute')
  })

  it('reorders images by dragging one image onto another', () => {
    const onContentChange = vi.fn()
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={onContentChange} />)

    fireEvent.dragStart(screen.getByTestId('task-image-a'))
    fireEvent.drop(screen.getByTestId('task-image-b'))

    expect(onContentChange).toHaveBeenCalledWith({
      images: [
        expect.objectContaining({ id: 'b' }),
        expect.objectContaining({ id: 'a' }),
      ],
    })
  })

  it('keeps the image grid stable without opening a hover focus preview', () => {
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    const grid = screen.getByTestId('task-image-grid')
    const firstImage = screen.getByTestId('task-image-a')
    const secondImage = screen.getByTestId('task-image-b')

    expect(grid.className).toContain('grid-cols-2')
    expect(screen.queryByTestId('task-image-focus-preview')).toBeNull()
    fireEvent.mouseEnter(secondImage)
    expect(grid.className).toContain('grid-cols-2')
    expect(screen.queryByTestId('task-image-focus-preview')).toBeNull()
    expect(secondImage.className).toContain('relative')
    expect(secondImage.className).toContain('cursor-pointer')
    expect(secondImage.className).not.toContain('opacity-0')
    expect(firstImage.className).not.toContain('opacity-0')

    fireEvent.mouseLeave(grid)
    expect(grid.className).toContain('grid-cols-2')
    expect(screen.queryByTestId('task-image-focus-preview')).toBeNull()
    expect(secondImage.className).toContain('relative')
    expect(secondImage.className).not.toContain('opacity-0')
  })

  it('uses a three-column image grid once four or more task images are present', () => {
    const segment = taskSegment()
    segment.content.images = [
      ...(segment.content.images ?? []),
      { id: 'c', source_type: 'input', file_path: 'c.png', file_name: 'c.png' },
      { id: 'd', source_type: 'input', file_path: 'd.png', file_name: 'd.png' },
    ]

    render(<TaskSegmentEditor segment={segment} onContentChange={vi.fn()} />)

    expect(screen.getByTestId('task-image-grid').className).toContain('grid-cols-3')
  })

  it('uses locale messages for task mode and prompt labels', () => {
    render(
      <LocaleContext.Provider value="zh">
        <TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />
      </LocaleContext.Provider>,
    )

    expect(screen.getByRole('combobox').textContent).toContain('首尾生视频')
    expect(screen.getByRole('textbox', { name: '提示词' })).not.toBeNull()
    expect(screen.getByLabelText('任务图片拖放区域')).not.toBeNull()
  })

  it('opens an @ resource menu with task images and populated media tracks', () => {
    const onContentChange = vi.fn()
    const audio = videoSegment(0, 3)
    audio.id = 'audio-segment'
    audio.content = { media_type: 'audio', file_path: 'voice.wav' }
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        mediaTracks={[
          mediaTrack('audio', [audio]),
          mediaTrack('video', [videoSegment(0, 3)]),
          { ...mediaTrack('video', []), id: 'empty-video-track', name: 'Empty video track' },
        ]}
        onContentChange={onContentChange}
      />,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    inputEditable(prompt, '@')

    const menu = screen.getByRole('listbox', { name: 'Reference resources' })
    expect(menu.parentElement?.classList.contains('comfyui-easy-media')).toBe(true)
    expect(menu.className).toContain('bg-popover')
    expect(menu.textContent).toContain('Picture 1')
    expect(menu.textContent).toContain('Picture 2')
    expect(menu.textContent).toContain('Audio 1')
    expect(menu.textContent).toContain('Audio 2')
    expect(menu.textContent).toContain('Video 1')
    expect(menu.textContent).not.toContain('Empty video track')
    expect(screen.getByRole('option', { name: /Audio 1 Source video track/ })).not.toBeNull()
    expect(screen.getByRole('option', { name: /Audio 2 Voice track/ })).not.toBeNull()

    expect(screen.getByRole('option', { name: /Picture 1/ }).getAttribute('aria-selected')).toBe('true')
    fireEvent.keyDown(prompt, { key: 'Enter' })

    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '@Picture 1' })
    expect(screen.queryByRole('listbox', { name: 'Reference resources' })).toBeNull()
    const chip = prompt.querySelector('[data-prompt-reference-token="@Picture 1"]')
    expect(chip?.querySelector('img')?.getAttribute('src')).toContain('a.png')
    expect((chip as HTMLElement | null)?.style.color).toBe('var(--multitrack-task-bg)')
  })

  it('lists MiniMax references as the plan numbers them and inserts official tags', () => {
    const onContentChange = vi.fn()
    const voice = { ...videoSegment(0, 3), id: 'voice', content: { media_type: 'audio' as const, file_path: 'voice.wav' } }
    const hum = { ...videoSegment(0, 3), id: 'hum', content: { media_type: 'audio' as const, file_path: 'hum.wav' } }
    const refSegment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const } }
    render(
      <TaskSegmentEditor
        segment={refSegment}
        format="MiniMax"
        mediaTracks={[
          mediaTrack('audio', [voice]),
          { ...mediaTrack('audio', [hum]), id: 'muted-track', name: 'Muted track', muted: true },
          mediaTrack('video', [videoSegment(0, 3)]),
          { ...mediaTrack('video', [videoSegment(10, 20)]), id: 'later-video', name: 'Later video' },
        ]}
        onContentChange={onContentChange}
      />,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    inputEditable(prompt, '@')

    // The video soundtrack takes Audio 1; muted and out-of-range tracks give no reference.
    expect(screen.getByRole('option', { name: /Audio 1 Source video track soundtrack/ })).not.toBeNull()
    expect(screen.getByRole('option', { name: /Audio 2 Voice track/ })).not.toBeNull()
    expect(screen.getByRole('option', { name: /Video 1 Source video track/ })).not.toBeNull()
    const menu = screen.getByRole('listbox', { name: 'Reference resources' })
    expect(menu.textContent).not.toContain('Muted track')
    expect(menu.textContent).not.toContain('Later video')

    fireEvent.keyDown(prompt, { key: 'Enter' })
    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '<Picture 1>' })
  })

  it('numbers MiniMax frame-mode Picture resources to match H3 conditioning and skips continuation first frames', () => {
    const first = taskSegment()
    first.content.images = [
      { id: 'a', source_type: 'input', file_path: 'a.png', file_name: 'a.png' },
      { id: 'b', source_type: 'input', file_path: 'b.png', file_name: 'b.png' },
      { id: 'c', source_type: 'input', file_path: 'c.png', file_name: 'c.png' },
    ]
    const tracks = [mediaTrack('video', [videoSegment(0, 6)])]
    const { rerender } = render(
      <TaskSegmentEditor segment={first} trackSegments={[first]} format="MiniMax" mediaTracks={tracks} onContentChange={vi.fn()} />,
    )

    inputEditable(screen.getByRole('textbox', { name: 'Prompt' }), '@')
    expect(optionTexts()).toEqual(['Picture 1a.png', 'Picture 2c.png'])

    const continuation = {
      ...secondTaskSegment(),
      content: {
        ...secondTaskSegment().content,
        continuity_mode: 'context_anchor' as const,
        images: [
          { id: 'skip', source_type: 'input' as const, file_path: 'skip.png', file_name: 'skip.png' },
          { id: 'tail', source_type: 'input' as const, file_path: 'tail.png', file_name: 'tail.png' },
        ],
      },
    }
    rerender(
      <TaskSegmentEditor
        segment={continuation}
        trackSegments={[first, continuation]}
        format="MiniMax"
        mediaTracks={tracks}
        onContentChange={vi.fn()}
      />,
    )
    inputEditable(screen.getByRole('textbox', { name: 'Prompt' }), '@')
    expect(optionTexts()).toEqual(['Picture 1tail.png'])

    const l2v = { ...first, content: { ...first.content, task_mode: 'l2v' as const } }
    rerender(
      <TaskSegmentEditor segment={l2v} trackSegments={[l2v]} format="MiniMax" mediaTracks={tracks} onContentChange={vi.fn()} />,
    )
    inputEditable(screen.getByRole('textbox', { name: 'Prompt' }), '@')
    expect(optionTexts()).toEqual(['Picture 1c.png'])
  })

  it('shows the reference tabs and explains that other modes use no reference media', () => {
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        format="MiniMax"
        mediaTracks={[mediaTrack('audio', [{ ...videoSegment(0, 3), content: { media_type: 'audio', file_path: 'voice.wav' } }])]}
        onContentChange={vi.fn()}
      />,
    )

    expect(screen.getByRole('tab', { name: 'Images 2/9' })).not.toBeNull()
    activateTab('Audio')
    expect(screen.getByTestId('task-media-unused-audio').textContent).toContain('This mode does not use reference videos or audio.')
  })

  it('numbers timeline and uploaded references the way the sampler receives them', () => {
    const segment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const,
      videos: [{ id: 'clip', source_type: 'input' as const, file_path: 'clip.mp4', file_name: 'clip.mp4' }],
      audios: [{ id: 'line', source_type: 'input' as const, file_path: 'line.wav', file_name: 'line.wav' }],
    } }
    render(
      <TaskSegmentEditor
        segment={segment}
        format="MiniMax"
        mediaTracks={[
          mediaTrack('video', [videoSegment(0, 3)]),
          mediaTrack('audio', [{ ...videoSegment(0, 3), content: { media_type: 'audio', file_path: 'voice.wav' } }]),
        ]}
        onContentChange={vi.fn()}
      />,
    )

    activateTab('Videos 2/3')
    expect(screen.getByTestId('task-media-index-track:video-track').textContent).toBe('Video 1')
    expect(screen.getByTestId('task-media-index-upload:clip').textContent).toBe('Video 2')
    activateTab('Audio 2/3')
    // Both video soundtracks come first, then the voice track and the uploaded line.
    expect(screen.getByTestId('task-media-index-soundtrack:track:video-track').textContent).toBe('Audio 1')
    expect(screen.getByTestId('task-media-soundtrack:upload:clip').textContent).toContain('Video 2 · clip.mp4')
    expect(screen.getByTestId('task-media-index-soundtrack:upload:clip').textContent).toBe('Audio 2')
    expect(screen.getByTestId('task-media-index-track:audio-track').textContent).toBe('Audio 3')
    expect(screen.getByTestId('task-media-index-upload:line').textContent).toBe('Audio 4')
    expect(screen.getByTestId('task-media-upload:line').textContent).toContain('Whole clip, up to 15s')
  })

  it('stores timeline settings in the shown order and changes uploads in place', () => {
    const onContentChange = vi.fn()
    const line = { id: 'line', source_type: 'input' as const, file_path: 'line.wav' }
    const segment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const, audios: [line] } }
    render(
      <TaskSegmentEditor
        segment={segment}
        format="MiniMax"
        mediaTracks={[mediaTrack('audio', [{ ...videoSegment(0, 3), content: { media_type: 'audio', file_path: 'voice.wav' } }])]}
        onContentChange={onContentChange}
      />,
    )
    activateTab('Audio 2/3')

    fireEvent.click(screen.getByTestId('task-media-fit-track:audio-track'))
    expect(onContentChange).toHaveBeenLastCalledWith({ audios: [
      { id: expect.any(String), source_type: 'track', track_id: 'audio-track', fit: false }, line,
    ] })

    fireEvent.click(screen.getByTestId('task-media-muted-upload:line'))
    expect(onContentChange).toHaveBeenLastCalledWith({ audios: [{ ...line, muted: true }] })

    fireEvent.dragStart(screen.getByTestId('task-media-upload:line'))
    fireEvent.dragOver(screen.getByTestId('task-media-track:audio-track'))
    fireEvent.drop(screen.getByTestId('task-media-track:audio-track'))
    expect(onContentChange).toHaveBeenLastCalledWith({ audios: [
      line, { id: expect.any(String), source_type: 'track', track_id: 'audio-track' },
    ] })
  })

  it('lists excluded timeline audio with its reason and includes it for this task only', () => {
    const onContentChange = vi.fn()
    const audio = (id: string) => ({ ...videoSegment(0, 3), id, content: { media_type: 'audio' as const, file_path: `${id}.wav` } })
    const segment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const } }
    render(
      <TaskSegmentEditor
        segment={segment}
        format="MiniMax"
        mediaTracks={[
          mediaTrack('audio', [audio('bed')]),
          { ...mediaTrack('audio', [audio('song')]), id: 'song-track', name: 'Song', audio_locked: true },
        ]}
        onContentChange={onContentChange}
      />,
    )
    activateTab('Audio 1/3')

    const song = screen.getByTestId('task-media-track:song-track')
    expect(song.dataset.status).toBe('excluded')
    expect(song.textContent).toContain('Locked: generation audio')
    fireEvent.click(screen.getByTestId('task-media-muted-track:song-track'))
    expect(onContentChange).toHaveBeenLastCalledWith({ audios: [
      { id: expect.any(String), source_type: 'track', track_id: 'audio-track' },
      { id: expect.any(String), source_type: 'track', track_id: 'song-track', muted: false },
    ] })
  })

  it('turns a video soundtrack off from the audio tab and shows silent videos without one', () => {
    const onContentChange = vi.fn()
    const segment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const,
      videos: [{ id: 'quiet', source_type: 'input' as const, file_path: 'quiet.mp4', file_name: 'quiet.mp4', has_audio: false }] } }
    render(
      <TaskSegmentEditor
        segment={segment}
        format="MiniMax"
        mediaTracks={[mediaTrack('video', [videoSegment(0, 3)])]}
        onContentChange={onContentChange}
      />,
    )
    activateTab('Audio 0/3')

    expect(screen.getByTestId('task-media-index-soundtrack:track:video-track').textContent).toBe('Audio 1')
    expect(screen.getByTestId('task-media-soundtrack:upload:quiet').textContent).toContain('No audio track')
    fireEvent.click(screen.getByTestId('task-media-soundtrack-soundtrack:track:video-track'))
    expect(onContentChange).toHaveBeenLastCalledWith({ videos: [
      { id: expect.any(String), source_type: 'track', track_id: 'video-track', soundtrack: false },
      segment.content.videos[0],
    ] })
  })

  it('keeps adding videos after a locked video, which stays first', () => {
    const segment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const,
      videos: [{ id: 'clip', source_type: 'input' as const, file_path: 'clip.mp4' }] } }
    render(
      <TaskSegmentEditor
        segment={segment}
        format="MiniMax"
        mediaTracks={[{ ...mediaTrack('video', [videoSegment(0, 3)]), audio_locked: true }]}
        onContentChange={vi.fn()}
      />,
    )
    activateTab('Videos 2/3')

    expect(screen.getByTestId('task-media-index-locked:video-track').textContent).toBe('Video 1')
    expect(screen.getByTestId('task-media-index-upload:clip').textContent).toBe('Video 2')
    expect(screen.getByRole('button', { name: 'Add video' })).not.toBeNull()
  })

  it('shares and deletes an uploaded reference across tasks', () => {
    const onTrackSegmentsContentChange = vi.fn()
    const clip = { id: 'clip', source_type: 'input' as const, file_path: 'clip.mp4' }
    const first = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const, videos: [clip] } }
    const second = secondTaskSegment()
    const editor = (segments: MultiTrackSegment[]) => (
      <TaskSegmentEditor
        segment={segments[0]}
        trackSegments={segments}
        format="MiniMax"
        onContentChange={vi.fn()}
        onTrackSegmentsContentChange={onTrackSegmentsContentChange}
      />
    )
    const { rerender } = render(editor([first, second]))
    activateTab('Videos 1/3')

    fireEvent.click(screen.getByTestId('task-media-shared-upload:clip'))
    expect(onTrackSegmentsContentChange).toHaveBeenLastCalledWith([
      { segmentId: first.id, patch: { videos: [{ ...clip, shared_reference: true }] } },
      { segmentId: second.id, patch: { videos: [
        { ...clip, id: expect.any(String), shared_reference: true, shared_reference_copy: true },
      ] } },
    ])

    rerender(editor([
      { ...first, content: { ...first.content, videos: [{ ...clip, shared_reference: true }] } },
      { ...second, content: { ...second.content, videos: [
        { ...clip, id: 'copy', shared_reference: true, shared_reference_copy: true },
      ] } },
    ]))
    fireEvent.click(screen.getByTestId('task-media-delete-upload:clip'))
    expect(onTrackSegmentsContentChange).toHaveBeenLastCalledWith([
      { segmentId: first.id, patch: { videos: [] } },
      { segmentId: second.id, patch: { videos: [] } },
    ])
  })

  it('lists uploaded MiniMax references in the @ menu by file name', () => {
    const segment = { ...taskSegment(), content: { ...taskSegment().content, task_mode: 'ref' as const,
      audios: [{ id: 'line', source_type: 'input' as const, file_path: 'line.wav', file_name: 'line.wav' }] } }
    render(<TaskSegmentEditor segment={segment} format="MiniMax" onContentChange={vi.fn()} />)

    inputEditable(screen.getByRole('textbox', { name: 'Prompt' }), '@')
    expect(screen.getByRole('option', { name: /Audio 1 line\.wav/ })).not.toBeNull()
  })

  it('shows the interactive MiniMax placeholder only for an empty prompt', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = ''
    const { rerender } = render(
      <LocaleContext.Provider value="zh">
        <TaskSegmentEditor segment={segment} format="MiniMax" onContentChange={onContentChange} />
      </LocaleContext.Provider>,
    )

    const prompt = screen.getByRole('textbox', { name: '提示词' })
    expect(prompt.getAttribute('data-placeholder')).toBe('参考模式下最多支持9张图片，3个音频，3个视频， 输入文字或 @ 参考内容， 自由组合图、文、音，视频多元素，定义精彩互动。例如 <Picture 1> 模仿 <Video 1> 的动作，音色参考 <Audio 1>。')
    expect(prompt.textContent).toBe('')

    const placeholderTrigger = screen.getByRole('button', { name: '打开引用资源' })
    expect(placeholderTrigger.className).toContain('prompt-reference-chip')
    fireEvent.click(placeholderTrigger)
    fireEvent.click(screen.getByRole('option', { name: /图片1/ }))
    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '<Picture 1>' })

    rerender(
      <LocaleContext.Provider value="zh">
        <TaskSegmentEditor segment={segment} format="Seedance" onContentChange={onContentChange} />
      </LocaleContext.Provider>,
    )
    expect(screen.getByRole('textbox', { name: '提示词' }).getAttribute('data-placeholder')).toBe('双击描述您想要生成的内容...')
    expect(screen.queryByRole('button', { name: '打开引用资源' })).toBeNull()
  })

  it('restores the MiniMax placeholder immediately after deleting back to empty', () => {
    const onContentChange = vi.fn()
    render(<TaskSegmentEditor segment={taskSegment()} format="MiniMax" onContentChange={onContentChange} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    prompt.innerHTML = '<br>'
    fireEvent.input(prompt)

    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '' })
    expect(prompt.textContent).toBe('')
    expect(screen.getByRole('button', { name: 'Open reference resources' })).not.toBeNull()
  })

  it('does not open the resource menu when clicking prompt text that already contains @', () => {
    const segment = taskSegment()
    segment.content.user_prompt = 'Keep this @ character'
    render(<TaskSegmentEditor segment={segment} onContentChange={vi.fn()} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    fireEvent.focus(prompt)
    fireEvent.click(prompt)

    expect(screen.queryByRole('listbox', { name: 'Reference resources' })).toBeNull()
  })

  it('centers the empty reference state below its header', () => {
    const segment = taskSegment()
    segment.content.images = []
    render(<TaskSegmentEditor segment={segment} mediaTracks={[]} onContentChange={vi.fn()} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    inputEditable(prompt, '@')

    const menu = screen.getByRole('listbox', { name: 'Reference resources' })
    const emptyState = screen.getByTestId('reference-resources-empty')
    expect(menu.className).toContain('h-64')
    expect(emptyState.className).toContain('flex-1')
    expect(emptyState.className).toContain('items-center')
    expect(emptyState.className).toContain('justify-center')
    expect(emptyState.className).toContain('text-center')
    expect(emptyState.textContent).toContain('Add task images or media clips to a track first.')
  })

  it('highlights official media tags with thumbnails, Lucide icons, and track colors', () => {
    const segment = taskSegment()
    segment.content.user_prompt = '<Picture 1> <Audio 1> <Audio 2> <Video 1>'
    const audio = videoSegment(0, 3)
    audio.id = 'audio-segment'
    audio.content = { media_type: 'audio', file_path: 'voice.wav' }
    render(
      <TaskSegmentEditor
        segment={segment}
        mediaTracks={[
          mediaTrack('audio', [audio]),
          mediaTrack('video', [videoSegment(0, 3)]),
        ]}
        onContentChange={vi.fn()}
      />,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    const chips = prompt.querySelectorAll('[data-prompt-reference-token]')
    expect(chips).toHaveLength(4)
    expect(chips[0].querySelector('img')?.getAttribute('src')).toContain('a.png')
    expect(chips[1].querySelector('[data-reference-icon="audio"] svg.lucide')).not.toBeNull()
    expect(chips[2].querySelector('[data-reference-icon="audio"] svg.lucide')).not.toBeNull()
    expect(chips[3].querySelector('[data-reference-icon="video"] svg.lucide')).not.toBeNull()
    expect((chips[0] as HTMLElement).className).toContain('align-middle')
    expect((chips[0] as HTMLElement).className).toContain('items-center')
    expect((chips[0] as HTMLElement).className).toContain('leading-none')
    expect((chips[0] as HTMLElement).className).toContain('rounded-md')
    expect((chips[0] as HTMLElement).className).toContain('cursor-pointer')
    expect(chips[0].querySelector('span:last-child')?.className).toContain('items-center')
    expect((chips[0] as HTMLElement).style.borderColor).toBe('var(--multitrack-task-bg)')
    expect((chips[0] as HTMLElement).style.backgroundColor).toContain('color-mix')
    expect((chips[1] as HTMLElement).style.color).toBe('var(--multitrack-video-waveform)')
    expect((chips[1] as HTMLElement).style.borderColor).toBe('var(--multitrack-video-waveform)')
    expect((chips[2] as HTMLElement).style.color).toBe('var(--multitrack-audio-waveform)')
    expect((chips[2] as HTMLElement).style.borderColor).toBe('var(--multitrack-audio-waveform)')
    expect((chips[3] as HTMLElement).style.color).toBe('var(--multitrack-video-waveform)')
    expect((chips[3] as HTMLElement).style.borderColor).toBe('var(--multitrack-video-waveform)')
  })

  it('renders H3 tags as typed chips and emphasizes dialogue text and section headings', () => {
    const segment = taskSegment()
    segment.content.user_prompt = '<Subject 12> (S1,S2) says <d>[Chinese] 你好</d> [English] [Shot 3] <scenetrans> <cutoff> subject_definitions: subject summary: overview retention_analysis: retention detailed_description: detail overall_soundscape: sound non_diegetic_music: music 主体定义：主体 留存分析:结果 详细描述：细节 整体声景:声音 非叙事性音乐：安静 [reference generation]'
    render(<TaskSegmentEditor segment={segment} onContentChange={vi.fn()} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    const semantics = prompt.querySelectorAll('[data-prompt-semantic-token]')
    expect(Array.from(semantics, (item) => item.textContent)).toEqual([
      '<Subject 12>',
      '(S1,S2)',
      '<d>',
      '[Chinese]',
      '</d>',
      '[English]',
      '[Shot 3]',
      '<scenetrans>',
      '<cutoff>',
    ])
    expect(Array.from(semantics).every((item) => item.className.includes('prompt-reference-chip'))).toBe(true)
    expect((semantics[0] as HTMLElement).style.color).toBe('var(--highlight)')
    expect(semantics[0].querySelector('[data-semantic-icon="subject"] svg.lucide')).not.toBeNull()
    expect((semantics[1] as HTMLElement).style.color).toBe('var(--prompt-semantic)')
    expect((semantics[2] as HTMLElement).style.color).toBe('var(--prompt-dialogue)')
    expect(semantics[2].querySelector('[data-semantic-icon="dialogue"] svg.lucide')).not.toBeNull()
    expect((semantics[3] as HTMLElement).style.color).toBe('')
    expect(semantics[3].className).toContain('border-border')
    expect(semantics[3].className).toContain('bg-background')
    expect(semantics[3].className).toContain('text-foreground')
    expect((semantics[3] as HTMLElement).style.borderColor).toBe('')
    expect((semantics[5] as HTMLElement).style.color).toBe('')
    expect(semantics[5].className).toContain('border-border')
    expect(semantics[5].className).toContain('bg-background')
    expect((semantics[4] as HTMLElement).style.color).toBe('var(--prompt-dialogue)')
    expect((semantics[6] as HTMLElement).style.color).toBe('')
    expect(semantics[6].className).toContain('border-border')
    expect(semantics[6].className).toContain('bg-background')
    expect(semantics[6].className).toContain('text-foreground')
    expect((semantics[6] as HTMLElement).style.borderColor).toBe('')
    const dialogue = prompt.querySelector('[data-prompt-dialogue-content]')
    expect(dialogue?.className).toContain('font-semibold')
    expect(dialogue?.className).toContain('text-muted-foreground')
    expect(dialogue?.textContent).toBe(' 你好')
    const emphasis = prompt.querySelectorAll('[data-prompt-emphasis-text]')
    expect(Array.from(emphasis, (item) => item.textContent)).toEqual([
      'subject_definitions: ',
      'summary: ',
      'retention_analysis: ',
      'detailed_description: ',
      'overall_soundscape: ',
      'non_diegetic_music: ',
      '主体定义：',
      '留存分析:',
      '详细描述：',
      '整体声景:',
      '非叙事性音乐：',
    ])
    expect(Array.from(emphasis).every((item) => (
      item.className.includes('font-semibold') && item.className.includes('text-muted-foreground')
    ))).toBe(true)
    expect(prompt.textContent).toContain('[reference generation]')
  })

  it('inserts a plain line break after an H3 section heading without duplicating it', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = 'non_diegetic_music:'
    render(<TaskSegmentEditor segment={segment} onContentChange={onContentChange} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    const heading = prompt.querySelector('[data-prompt-emphasis-text]')
    expect(heading?.textContent).toBe('non_diegetic_music:')

    prompt.focus()
    const selection = window.getSelection()
    const range = document.createRange()
    range.setStartAfter(heading as Node)
    range.collapse(true)
    selection?.removeAllRanges()
    selection?.addRange(range)
    fireEvent.keyDown(prompt, { key: 'Enter' })

    expect(onContentChange).toHaveBeenLastCalledWith({
      user_prompt: 'non_diegetic_music:\n',
    })
    expect(prompt.querySelectorAll('[data-prompt-emphasis-text]')).toHaveLength(1)
    expect(prompt.textContent?.match(/non_diegetic_music:/g)).toHaveLength(1)
  })

  it('does not restore a stale H3 heading after replacing the full prompt', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = 'subject_definitions: old subject'
    render(<TaskSegmentEditor segment={segment} onContentChange={onContentChange} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    const staleHeading = prompt.querySelector('[data-prompt-emphasis-text]') as HTMLElement
    staleHeading.textContent = ''
    while (staleHeading.nextSibling) staleHeading.nextSibling.remove()
    prompt.append(document.createTextNode('subject_definitions: new subject'))
    fireEvent.input(prompt)

    expect(onContentChange).toHaveBeenLastCalledWith({
      user_prompt: 'subject_definitions: new subject',
    })
    expect(prompt.textContent?.match(/subject_definitions:/g)).toHaveLength(1)
  })

  it('opens the reference picker from media chips and preserves their token syntax when replacing them', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = '@Picture 1 then <Picture 2>'
    const audio = videoSegment(0, 3)
    audio.id = 'audio-segment'
    audio.content = { media_type: 'audio', file_path: 'voice.wav' }
    render(
      <TaskSegmentEditor
        segment={segment}
        mediaTracks={[
          mediaTrack('audio', [audio]),
          mediaTrack('video', [videoSegment(0, 3)]),
        ]}
        onContentChange={onContentChange}
      />,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    fireEvent.click(prompt.querySelector('[data-prompt-reference-token="@Picture 1"]') as HTMLElement)
    fireEvent.click(screen.getByRole('option', { name: /Video 1 Source video track/ }))
    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '@Video 1 then <Picture 2>' })

    fireEvent.click(prompt.querySelector('[data-prompt-reference-token="<Picture 2>"]') as HTMLElement)
    fireEvent.click(screen.getByRole('option', { name: /Audio 2 Voice track/ }))
    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '@Video 1 then <Audio 2>' })
  })

  it('keeps reference tokens stable when typing adjacent text', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = '@Picture 1'
    render(<TaskSegmentEditor segment={segment} onContentChange={onContentChange} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    const chip = prompt.querySelector('[data-prompt-reference-token="@Picture 1"]')
    expect(chip).not.toBeNull()
    chip?.after(document.createTextNode(' moves forward'))
    fireEvent.input(prompt)

    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '@Picture 1 moves forward' })
    expect(prompt.querySelector('[data-prompt-reference-token="@Picture 1"]')).toBe(chip)
  })

  it('pastes plain text into the prompt without bubbling to the ComfyUI canvas', () => {
    const onContentChange = vi.fn()
    const onCanvasPaste = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = ''
    render(
      <div onPaste={onCanvasPaste}>
        <TaskSegmentEditor segment={segment} onContentChange={onContentChange} />
      </div>,
    )

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    prompt.focus()
    const range = document.createRange()
    range.selectNodeContents(prompt)
    range.collapse(false)
    const selection = window.getSelection()
    selection?.removeAllRanges()
    selection?.addRange(range)
    fireEvent.paste(prompt, {
      clipboardData: {
        getData: (type: string) => type === 'text/plain' ? '<Picture 1> moves' : '',
      },
    })

    expect(onCanvasPaste).not.toHaveBeenCalled()
    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: '<Picture 1> moves' })
    expect(prompt.querySelector('[data-prompt-reference-token="<Picture 1>"]')).not.toBeNull()
  })

  it('copies newly inserted reference chips as their prompt tag text', () => {
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    inputEditable(prompt, '@')
    fireEvent.keyDown(prompt, { key: 'Enter' })
    expect(prompt.querySelector('[data-prompt-reference-token="@Picture 1"]')).not.toBeNull()

    const selection = window.getSelection()
    const selectAll = document.createRange()
    selectAll.selectNodeContents(prompt)
    selection?.removeAllRanges()
    selection?.addRange(selectAll)
    const setData = vi.fn()
    fireEvent.copy(prompt, {
      clipboardData: { setData },
    })

    expect(setData).toHaveBeenCalledWith('text/plain', '@Picture 1')
  })

  it('deletes a reference chip as one atomic value with Backspace', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.user_prompt = 'Before <Picture 1> after'
    render(<TaskSegmentEditor segment={segment} onContentChange={onContentChange} />)

    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    const chip = prompt.querySelector('[data-prompt-reference-token="<Picture 1>"]')
    expect(chip).not.toBeNull()
    prompt.focus()
    const selection = window.getSelection()
    const range = document.createRange()
    range.setStartAfter(chip!)
    range.collapse(true)
    selection?.removeAllRanges()
    selection?.addRange(range)

    fireEvent.keyDown(prompt, { key: 'Backspace' })

    expect(onContentChange).toHaveBeenLastCalledWith({ user_prompt: 'Before  after' })
    expect(prompt.querySelector('[data-prompt-reference-token]')).toBeNull()
  })

  it('loads system prompt options once and matches the current task state locally', async () => {
    const onContentChange = vi.fn()
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        items: [
          { task_type: 't2v', system_prompt: 'Default text-to-video template' },
          { task_type: 'i2v', system_prompt: 'Default image-to-video template' },
          { task_type: 'r2v', system_prompt: 'Default reference-to-video template' },
          { task_type: 'rv2v', system_prompt: 'Default reference-edit template' },
          { modes: ['default', 'l2v'], format: 'MiniMax', system_prompt: 'MiniMax base template' },
          { modes: ['ref', 'edit'], format: 'MiniMax', system_prompt: 'MiniMax reference template' },
        ],
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    const { rerender, unmount } = render(<TaskSegmentEditor segment={taskSegment()} onContentChange={onContentChange} />)

    fireEvent.click(screen.getByRole('button', { name: 'System Prompt' }))
    const systemPrompt = await screen.findByRole('textbox', { name: 'System Prompt' }) as HTMLElement
    await waitFor(() => {
      expect(systemPrompt.textContent).toBe('Default image-to-video template')
    })

    const resetSegment = {
      ...taskSegment(),
      content: {
        ...taskSegment().content,
        system_prompt: '',
      },
    }
    rerender(<TaskSegmentEditor segment={resetSegment} onContentChange={onContentChange} />)
    expect(systemPrompt.textContent).toBe('Default image-to-video template')

    const refSegment = {
      ...taskSegment(),
      content: {
        ...taskSegment().content,
        task_mode: 'ref' as const,
      },
    }
    rerender(<TaskSegmentEditor segment={refSegment} onContentChange={onContentChange} />)
    await waitFor(() => {
      expect(systemPrompt.textContent).toBe('Default reference-to-video template')
    })

    rerender(
      <TaskSegmentEditor
        segment={refSegment}
        videoSegments={[videoSegment(2, 5)]}
        onContentChange={onContentChange}
      />,
    )
    await waitFor(() => {
      expect(systemPrompt.textContent).toBe('Default reference-edit template')
    })

    rerender(<TaskSegmentEditor segment={resetSegment} format="MiniMax" onContentChange={onContentChange} />)
    await waitFor(() => {
      expect(systemPrompt.textContent).toBe('MiniMax base template')
    })

    rerender(<TaskSegmentEditor segment={refSegment} format="MiniMax" onContentChange={onContentChange} />)
    await waitFor(() => {
      expect(systemPrompt.textContent).toBe('MiniMax reference template')
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith('/easy-media/prompt/system-prompts')

    unmount()
    render(<TaskSegmentEditor segment={refSegment} onContentChange={onContentChange} />)
    fireEvent.click(screen.getByRole('button', { name: 'System Prompt' }))
    const remountedSystemPrompt = await screen.findByRole('textbox', { name: 'System Prompt' }) as HTMLElement
    expect(remountedSystemPrompt.textContent).toBe('Default reference-to-video template')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('edits a customized system prompt and highlights complete placeholders', () => {
    const onContentChange = vi.fn()
    const customizedSegment = {
      ...taskSegment(),
      content: {
        ...taskSegment().content,
        system_prompt: 'Create {subject} in <style> with <Picture 1> and @图片1',
      },
    }
    const { container } = render(
      <TooltipProvider>
        <TaskSegmentEditor segment={customizedSegment} onContentChange={onContentChange} />
      </TooltipProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'System Prompt' }))
    const textarea = screen.getByRole('textbox', { name: 'System Prompt' }) as HTMLElement
    const highlightedVariables = container.querySelectorAll('[data-system-prompt-variable="true"]')

    expect(textarea.getAttribute('contenteditable')).toBe('true')
    expect(textarea.classList.contains('text-transparent')).toBe(false)
    expect(textarea.classList.contains('caret-foreground')).toBe(true)
    expect(Array.from(highlightedVariables, (item) => item.textContent)).toEqual(['{subject}', '<style>', '<Picture 1>'])
    expect(textarea.querySelectorAll('[data-prompt-reference-token]')).toHaveLength(0)
    expect(textarea.textContent).toBe('Create {subject} in <style> with <Picture 1> and @图片1')

    inputEditable(textarea, 'Create {character} in <location>')

    expect(onContentChange).toHaveBeenCalledWith({ system_prompt: 'Create {character} in <location>' })
  })

  it('keeps the caret position when completing a highlighted tag after a line break', () => {
    const onContentChange = vi.fn()
    const segment = taskSegment()
    segment.content.system_prompt = 'first\n<style'
    render(
      <TooltipProvider>
        <TaskSegmentEditor segment={segment} onContentChange={onContentChange} />
      </TooltipProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'System Prompt' }))
    const editor = screen.getByRole('textbox', { name: 'System Prompt' })
    const secondLine = editor.childNodes[2]
    expect(secondLine.nodeType).toBe(Node.TEXT_NODE)
    const textNode = secondLine as Text
    textNode.insertData(textNode.length, '>')
    const range = document.createRange()
    range.setStart(textNode, textNode.length)
    range.collapse(true)
    const selection = window.getSelection()
    selection?.removeAllRanges()
    selection?.addRange(range)
    fireEvent.input(editor)

    expect(onContentChange).toHaveBeenLastCalledWith({ system_prompt: 'first\n<style>' })
    const highlighted = editor.querySelector('[data-system-prompt-variable="true"]')
    expect(highlighted?.textContent).toBe('<style>')
    expect(selection?.anchorNode).toBe(highlighted?.firstChild)
    expect(selection?.anchorOffset).toBe('<style>'.length)
  })

  it('resets a customized system prompt with an icon button and tooltip', async () => {
    const onContentChange = vi.fn()
    const customizedSegment = {
      ...taskSegment(),
      content: {
        ...taskSegment().content,
        system_prompt: 'Customized system prompt',
      },
    }
    render(
      <TooltipProvider>
        <TaskSegmentEditor segment={customizedSegment} onContentChange={onContentChange} />
      </TooltipProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'System Prompt' }))
    const resetButton = screen.getByRole('button', { name: 'Reset system prompt' })

    expect(resetButton.textContent).toBe('')
    expect(resetButton.querySelector('svg.lucide-rotate-ccw')).not.toBeNull()

    fireEvent.focus(resetButton)
    const tooltip = await screen.findByRole('tooltip')
    expect(tooltip.textContent).toBe('Reset system prompt')

    fireEvent.click(resetButton)

    expect(onContentChange).toHaveBeenCalledWith({ system_prompt: '' })
  })

  it('does not show the system prompt reset button for a default system prompt', () => {
    render(<TaskSegmentEditor segment={taskSegment()} onContentChange={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: 'System Prompt' }))

    expect(screen.queryByRole('button', { name: 'Reset system prompt' })).toBeNull()
  })

  it('edits all task prompts in combined mode and hides image selection', () => {
    const onTrackSegmentsContentChange = vi.fn()
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        trackSegments={[taskSegment(), secondTaskSegment()]}
        onContentChange={vi.fn()}
        onTrackSegmentsContentChange={onTrackSegmentsContentChange}
      />,
    )

    activateTab('Combined')

    expect(screen.queryByLabelText('Task image drop zone')).toBeNull()
    expect(screen.queryByRole('button', { name: 'User Prompt' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'System Prompt' })).toBeNull()
    expect(screen.getByText('Use | to separate segments. Changes apply in real-time.')).not.toBeNull()
    inputEditable(screen.getByRole('textbox', { name: 'Prompt' }), 'First rewritten|Second rewritten')

    expect(onTrackSegmentsContentChange).toHaveBeenCalledWith([
      { segmentId: 'task-segment', patch: { user_prompt: 'First rewritten' } },
      { segmentId: 'task-segment-2', patch: { user_prompt: 'Second rewritten' } },
    ])
  })

  it('reads and writes each task selected A/B prompt in combined mode', () => {
    const onTrackSegmentsContentChange = vi.fn()
    const first = taskSegment()
    const second = secondTaskSegment()
    second.content.user_prompt_b = 'Selected B prompt'
    second.content.user_prompt_variant = 'b'
    render(
      <TaskSegmentEditor
        segment={first}
        trackSegments={[first, second]}
        onContentChange={vi.fn()}
        onTrackSegmentsContentChange={onTrackSegmentsContentChange}
      />,
    )

    activateTab('Combined')
    const prompt = screen.getByRole('textbox', { name: 'Prompt' })
    expect(prompt.textContent).toBe('Initial prompt|Selected B prompt')

    inputEditable(prompt, 'Updated A|Updated B')

    expect(onTrackSegmentsContentChange).toHaveBeenCalledWith([
      { segmentId: 'task-segment', patch: { user_prompt: 'Updated A' } },
      { segmentId: 'task-segment-2', patch: { user_prompt_b: 'Updated B' } },
    ])
  })

  it('creates and evenly distributes task segments when combined pasted text has more parts', () => {
    const onTrackSegmentsChange = vi.fn()
    render(
      <TaskSegmentEditor
        segment={taskSegment()}
        trackSegments={[taskSegment(), secondTaskSegment()]}
        totalFrames={10}
        onContentChange={vi.fn()}
        onTrackSegmentsChange={onTrackSegmentsChange}
      />,
    )

    activateTab('Combined')
    const prompt = screen.getByRole('textbox', { name: 'Prompt' }) as HTMLElement
    inputEditable(prompt, 'First pasted｜Second pasted|Third pasted')

    expect(prompt.textContent).toBe('First pasted|Second pasted|Third pasted')
    const highlight = screen.getByTestId('combined-prompt-highlight')
    expect(highlight.querySelectorAll('[data-pipe="true"]')).toHaveLength(2)
    expect(highlight.querySelector('[data-pipe="true"]')?.className).toContain('text-highlight')
    const updated = onTrackSegmentsChange.mock.lastCall?.[0] as MultiTrackSegment[]
    expect(updated).toHaveLength(3)
    expect(updated.map(({ start_frame, end_frame, content }) => ({
      start_frame,
      end_frame,
      user_prompt: content.user_prompt,
    }))).toEqual([
      { start_frame: 0, end_frame: 4, user_prompt: 'First pasted' },
      { start_frame: 4, end_frame: 7, user_prompt: 'Second pasted' },
      { start_frame: 7, end_frame: 10, user_prompt: 'Third pasted' },
    ])
    expect(updated[0].id).toBe('task-segment')
    expect(updated[1].id).toBe('task-segment-2')
    expect(updated[2]).toMatchObject({
      content: { media_type: 'none', task_mode: 'default', images: [] },
    })

    inputEditable(prompt, '')
    const cleared = onTrackSegmentsChange.mock.lastCall?.[0] as MultiTrackSegment[]
    expect(cleared).toHaveLength(1)
    expect(cleared[0]).toMatchObject({
      id: 'task-segment',
      start_frame: 0,
      end_frame: 10,
      content: { user_prompt: '' },
    })
  })

  it('shows and edits the selected task duration in the center of the footer', () => {
    const onDurationChange = vi.fn()
    const { rerender } = render(
      <TaskSegmentEditor
        segment={secondTaskSegment()}
        trackSegments={[taskSegment(), secondTaskSegment()]}
        frameRate={24}
        onContentChange={vi.fn()}
        onDurationChange={onDurationChange}
      />,
    )

    expect(screen.getByText('Segment 2').className).toContain('text-[10px]')
    expect(screen.getByText('Segment 2').className).toContain('text-primary')
    expect(screen.getByText('00:00:03').className).toContain('text-[10px]')

    fireEvent.click(screen.getByRole('button', { name: 'Edit task duration' }))
    expect(screen.queryByText('Segment 2')).toBeNull()
    expect(screen.queryByText('00:00:03')).toBeNull()
    const durationInput = screen.getByRole('textbox', { name: 'Duration' })
    expect(durationInput.className).toContain('tabular-nums')
    expect(durationInput.getAttribute('placeholder')).toBe('00:00:00')
    fireEvent.change(durationInput, { target: { value: '00:01:12' } })
    fireEvent.keyDown(durationInput, { key: 'Enter' })
    expect(onDurationChange).toHaveBeenCalledWith(1.5)

    const updatedSegment = { ...secondTaskSegment(), end_frame: 39 }
    rerender(
      <TaskSegmentEditor
        segment={updatedSegment}
        trackSegments={[taskSegment(), updatedSegment]}
        frameRate={24}
        onContentChange={vi.fn()}
        onDurationChange={onDurationChange}
      />,
    )
    expect(screen.getByText('00:01:12')).not.toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Edit task duration' }))
    const invalidDurationInput = screen.getByRole('textbox', { name: 'Duration' })
    fireEvent.change(invalidDurationInput, { target: { value: '00:61:00' } })
    fireEvent.blur(invalidDurationInput)
    expect(screen.getByText('00:01:12')).not.toBeNull()
    expect(onDurationChange).toHaveBeenCalledTimes(1)
  })

  it('uses responsive preview editor sizing without rendering the empty image picker as a button element', () => {
    const emptyImageSegment = {
      ...taskSegment(),
      content: {
        ...taskSegment().content,
        images: [],
      },
    }
    render(<TaskSegmentEditor segment={emptyImageSegment} onContentChange={vi.fn()} />)

    expect(screen.getByTestId('task-image-drop-zone').className).toContain('w-full')
    expect(screen.getByRole('button', { name: 'Task image drop zone' }).tagName).not.toBe('BUTTON')
    expect(screen.getByRole('textbox', { name: 'Prompt' }).className).toContain('text-[10px]')
  })

  it('shows connected image inputs in the media selector slot list', () => {
    const emptyImageSegment = {
      ...taskSegment(),
      content: {
        ...taskSegment().content,
        images: [],
      },
    }
    const sourceNode = {
      outputs: [{ shape: 0 }],
      imgs: [{ currentSrc: '/view?filename=reference.png&type=input' }],
    }
    const node = {
      inputs: [{ name: 'image', type: 'IMAGE', link: 7 }],
    }
    const app = {
      graph: {
        links: { 7: { origin_id: 3, origin_slot: 0 } },
        getNodeById: (id: number) => id === 3 ? sourceNode : null,
      },
    }

    render(
      <TaskSegmentEditor
        segment={emptyImageSegment}
        node={node}
        app={app}
        onContentChange={vi.fn()}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Task image drop zone' }))
    expect(screen.getByTestId('media-selector-mock').getAttribute('data-slot-items'))
      .toBe('__slot__:image')
  })
})

it('accepts native seconds, steps legal durations and cancels with Escape', () => {
  const segment = { ...taskSegment(), end_frame: 243, content: { ...taskSegment().content, continuity_mode: 'shot' as const } }
  const onDurationChange = vi.fn()
  render(<TooltipProvider><TaskSegmentEditor segment={segment} format="MiniMax" frameRate={24}
    nativePolicy={{ version: 2 }} onContentChange={vi.fn()} onDurationChange={onDurationChange} /></TooltipProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'Edit task duration' }))
  const input = screen.getByRole('textbox', { name: 'Duration' })
  fireEvent.change(input, { target: { value: '10s' } })
  fireEvent.keyDown(input, { key: 'ArrowUp' })
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(onDurationChange).toHaveBeenCalledWith(260 / 24)
  onDurationChange.mockClear()
  fireEvent.click(screen.getByRole('button', { name: 'Edit task duration' }))
  const secondInput = screen.getByRole('textbox', { name: 'Duration' })
  fireEvent.change(secondInput, { target: { value: '20s' } })
  fireEvent.keyDown(secondInput, { key: 'Escape' })
  expect(onDurationChange).not.toHaveBeenCalled()
})
