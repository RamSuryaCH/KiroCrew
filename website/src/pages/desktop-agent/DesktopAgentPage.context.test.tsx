/**
 * What goes with a request besides its words: the chips under the field, what a
 * cross leaves out, what a send names of them, and when they are dropped.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, calls, endDesktopAgentPageCase, enter, field, fx, mount, ready, resetDesktopAgentPageCase, sendDispatched, shortcut, state, type, viewIs, windowKeys } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import type { DesktopAgentContext } from '../../api/client/browserAndComputerUse'
import { i18nT } from '../../i18n/t'
import { FORGET_AFTER_MS } from './DesktopAgentPage'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

beforeEach(() => { resetDesktopAgentPageCase(); fx.sendTurn.mockReset().mockImplementation(sendDispatched); vi.spyOn(api, 'forgetDesktopAgentContext').mockResolvedValue({}); localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing') })
afterEach(() => { vi.useRealTimers(); endDesktopAgentPageCase() })

const BOTH: DesktopAgentContext = { id: 'c1', selection: true, document: 'budget.xlsx' }
const finds = (context?: DesktopAgentContext) =>
  vi.spyOn(api, 'summonDesktopAgent').mockImplementation(async () => { calls.push('summon'); return { front_app: { name: 'Notes', bundle_id: 'com.apple.Notes', ...(context && { context }) } } })
const chips = () => screen.queryByTestId('desktop-agent-context')
const leaveOut = (name: string) => fireEvent.click(screen.getByRole('button', { name: i18nT('desktopAgent.panel.context_leave_out', { name }) }))
const goes = () => { windowKeys.here = false; window.dispatchEvent(new Event('blur')) }
const comesBack = () => { windowKeys.here = true; window.dispatchEvent(new Event('focus')) }

async function summoned() {
  mount(state('idle'))
  await ready()
  await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
  act(() => shortcut())
  await waitFor(() => expect(calls).toContain('summon'))
  await act(async () => {})
}
async function sends(words = 'rewrite this') {
  type(words)
  enter()
  await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
}

describe('desktop agent panel: what goes with a request', () => {
  it('names the selection and the document under the field, and the send names them back', async () => {
    finds(BOTH)
    await summoned()
    expect(within(chips()!).getAllByRole('listitem').map(chip => chip.textContent)).toEqual([i18nT('desktopAgent.panel.context_selection'), 'budget.xlsx'])
    await sends()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, BOTH)
    expect(chips()).toBeNull()
  })

  it('says when only the start of the selected text fits', async () => {
    finds({ ...BOTH, cut: true })
    await summoned()
    expect(chips()).toHaveTextContent(i18nT('desktopAgent.panel.context_selection_cut'))
    finds({ id: 'c3', selection: false, too_long: true, document: '' })
    act(() => shortcut())
    await waitFor(() => expect(chips()).toHaveTextContent(i18nT('desktopAgent.panel.context_selection_too_long')))
  })

  it('a cross leaves its part out, keeps the keys in the field, and stays so when the app says the same again', async () => {
    finds(BOTH)
    await summoned()
    leaveOut(i18nT('desktopAgent.panel.context_selection'))
    expect(document.activeElement).toBe(field())
    act(goes)
    type('rewrite this')
    act(comesBack)
    await waitFor(() => expect(api.summonDesktopAgent).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(chips()).toHaveTextContent('budget.xlsx')
    expect(chips()).not.toHaveTextContent(i18nT('desktopAgent.panel.context_selection'))
    await sends()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, { ...BOTH, selection: false })
  })

  it('shows none when the app says neither, when the summon fails, and at rest', async () => {
    fx.attends = false
    finds()
    await summoned()
    expect(chips()).toBeNull()
    finds(BOTH)
    act(() => shortcut())
    await waitFor(() => expect(chips()).not.toBeNull())
    act(() => { goes(); fireEvent.blur(field(), { relatedTarget: null }) })
    await viewIs('orb')
    expect(chips()).toBeNull()
    vi.spyOn(api, 'summonDesktopAgent').mockRejectedValue(new Error('down'))
    act(() => shortcut())
    await viewIs('pill')
    await waitFor(() => expect(chips()).toBeNull())
  })

  it('reads the app again as the keys come back, so the chips are of the app the person was in', async () => {
    finds(BOTH)
    await summoned()
    type('sum this up')
    act(goes)
    finds({ id: 'c2', selection: false, document: 'ex.com' })
    act(comesBack)
    await waitFor(() => expect(chips()).toHaveTextContent('ex.com'))
    expect(chips()).not.toHaveTextContent('budget.xlsx')
  })

  it.each(['nothing', 'a draft'])('left with %s: a panel closed with no words drops what it found, one with words keeps it', async left => {
    fx.attends = false
    finds(BOTH)
    await summoned()
    if (left === 'a draft') type('rewrite')
    vi.useFakeTimers()
    act(() => { goes(); fireEvent.blur(field(), { relatedTarget: null }) })
    expect(api.forgetDesktopAgentContext).not.toHaveBeenCalled()
    // The attention ends first, and then the time runs.
    for (let i = 0; i < 2; i += 1) act(() => { vi.advanceTimersByTime(FORGET_AFTER_MS) })
    expect(vi.mocked(api.forgetDesktopAgentContext).mock.calls).toEqual(left === 'nothing' ? [['c1']] : [])
  })

  it('what a send finds and the panel never showed is not named', async () => {
    finds(BOTH)
    await summoned()
    // The person goes to another app and the panel asks from there.
    act(goes)
    finds({ id: 'c2', selection: true, document: '' })
    await sends()
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, BOTH)
  })
})

describe('desktop agent panel: a request that was not sent', () => {
  it('has its chips back for the retry, without what the person left out', async () => {
    finds(BOTH)
    await summoned()
    leaveOut('budget.xlsx')
    finds({ ...BOTH, id: 'c2' })
    fx.sendTurn.mockResolvedValue({ status: 'refused', reason: 'no' })
    await sends()
    await waitFor(() => expect(chips()).not.toBeNull())
    expect(chips()).not.toHaveTextContent('budget.xlsx')
    expect(field()).toHaveValue('rewrite this')
  })
})

describe('desktop agent panel: text nobody saw', () => {
  it.each([[false, 'stays out'], [true, 'goes along']])('chips on screen: %s, and what goes along %s', async seen => {
    fx.attends = seen
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    finds(BOTH)
    await summoned()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true })))
    expect(Boolean(chips())).toBe(seen)
    act(() => { fx.host?.setInput('Kiro, rewrite this'); fx.host?.onAutoSubmit() })
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalled())
    expect(api.askDesktopAgent).toHaveBeenCalledExactlyOnceWith(false, expect.any(String), undefined, ...(seen ? [BOTH] : []))
  })
})

describe('desktop agent panel: pointing at the icon while it listens', () => {
  it('shows what is selected now, so it goes with the next words', async () => {
    fx.attends = false
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    finds()
    await summoned()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true })))
    act(goes)
    finds(BOTH)
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await waitFor(() => expect(chips()).toHaveTextContent('budget.xlsx'))
  })
})
