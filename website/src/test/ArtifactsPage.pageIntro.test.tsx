/** The page guide of Artifacts. What a guide does on any page is pinned on Schedule and Discover (`*.pageIntro.test.tsx`). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Link, Route, Routes, useLocation } from 'react-router-dom'
import { createConnectedTestStore, renderHookWithProviders, renderWithProviders } from './helpers'
import ArtifactsPage, { VIRTUALIZE_AT } from '../pages/ArtifactsPage'
import { usePageIntro } from '../hooks/usePageIntro'
import { DURABLE_PREF_KEYS } from '../lib/uiPrefsKeys'
import { PREVIEW_FIRST_RUN_CARDS } from '../utils/previewFlags'

// Every viewer here is a teammate of a Shared Crew.
const mocks = vi.hoisted(() => ({ phone: false, artifacts: vi.fn(), artifactFolders: vi.fn(), createArtifactFolder: vi.fn(), createChatSlot: vi.fn(), viewerOwnerOk: async () => false, viewerOwnerOnlyActions: async () => [] }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, { get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue({ docs: [], providers: [], messages: [] })) }),
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mocks.phone }))
vi.mock('@virtuoso.dev/masonry', () => ({ VirtuosoMasonry: () => null }))

const guide = () => screen.queryByRole('region', { name: 'New here? What artifacts are' })
const press = (name: string) => fireEvent.click(within(guide()!).getByRole('button', { name }))
const Where = () => <span data-testid="where">{useLocation().pathname}</span>

async function visit() {
  const view = renderWithProviders(<>
    <Routes><Route path="/artifacts" element={<ArtifactsPage />} /><Route path="*" element={<Link to="/artifacts">back</Link>} /></Routes>
    <Link to="/library">away</Link><Where />
  </>, { store: createConnectedTestStore(), route: '/artifacts' })
  await screen.findByTestId('page-title')
  await act(async () => {})
  return view
}
async function typeFolderName() {
  fireEvent.click(screen.getByRole('button', { name: 'New folder' }))
  const field = await screen.findByRole('textbox', { name: 'New folder name' })
  fireEvent.change(field, { target: { value: 'Reports' } })
  return field
}

beforeEach(() => {
  mocks.phone = false
  window.history.replaceState(null, '', '/artifacts')
  localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
  mocks.artifacts.mockResolvedValue({ artifacts: [] })
  mocks.artifactFolders.mockResolvedValue({ folders: [] })
  mocks.createArtifactFolder.mockResolvedValue({ id: 'f1', name: 'Reports' })
  mocks.createChatSlot.mockResolvedValue({ key: 'new-chat', title: 'New chat' })
})
afterEach(() => { localStorage.clear(); sessionStorage.clear(); vi.clearAllMocks(); window.history.replaceState(null, '', '/') })

describe('the page guide of Artifacts', () => {
  it('is the first thing under the header, also for a teammate, and not there with the preview off', async () => {
    const { unmount } = await visit()
    expect(guide()!.parentElement!.previousElementSibling).toBeNull()
    unmount()
    localStorage.removeItem(PREVIEW_FIRST_RUN_CARDS)
    await visit()
    expect(guide()).toBeNull()
  })

  it('closes on Artifacts alone, and the focus goes to the content', async () => {
    await visit()
    const content = guide()!.parentElement!.parentElement
    press('Close this guide')
    expect(content).toHaveFocus()
    expect(content).toHaveAttribute('tabindex', '-1') // without it a browser would drop the focus
    expect(DURABLE_PREF_KEYS).toContain('kirocrew:page-intro-dismissed:artifacts')
    const shows = (page: 'schedule' | 'artifacts' | 'discover') => renderHookWithProviders(() => usePageIntro(page)).result.current.shown
    expect([shows('schedule'), shows('artifacts'), shows('discover')]).toEqual([true, false, true])
  })

  it('opens a new chat with the message in its box, and saves an open folder name', async () => {
    await visit()
    const field = await typeFolderName()
    act(() => field.blur()) // as a press on the button does
    press('Make one in chat')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/chat'))
    expect(mocks.createArtifactFolder).toHaveBeenCalledWith(expect.objectContaining({ name: 'Reports' }))
    const stored = Array.from({ length: sessionStorage.length }, (_, i) => sessionStorage.getItem(sessionStorage.key(i)!))
    expect(stored.join()).toContain('Write a one-page summary of this project')
  })

  it.each(['a folder name was opened', 'the page was left and opened again', 'the address changed'])('keeps the user where they are when %s meanwhile', async meanwhile => {
    let created = (_: { key: string; title: string }) => {}
    mocks.createChatSlot.mockImplementation(() => new Promise(resolve => { created = resolve }))
    const { store } = await visit()
    press('Make one in chat')
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    if (meanwhile === 'a folder name was opened') await typeFolderName()
    else if (meanwhile === 'the address changed') window.history.replaceState(null, '', '/library') // the page follows a moment later
    else for (const name of ['away', 'back']) fireEvent.click(await screen.findByRole('link', { name }))
    await act(async () => created({ key: 'new-chat', title: 'New chat' }))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-chat'))
    expect(screen.getByTestId('where')).toHaveTextContent('/artifacts')
  })

  it('lets a phone scroll the page while it shows, and the gallery alone after', async () => {
    mocks.phone = true
    localStorage.setItem('mc-artifacts-view', 'grid')
    mocks.artifacts.mockResolvedValue({ artifacts: Array.from({ length: VIRTUALIZE_AT }, (_, i) => ({ slug: `demo-${i}`, name: `Demo ${i}`, kind: 'markdown', version: 1, tags: [], source: 'chat', description: '', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z' })) })
    await visit()
    expect(screen.getByTestId('artifacts-scroll-host')).toHaveClass('overflow-y-auto')
    press('Close this guide')
    expect(screen.getByTestId('artifacts-scroll-host')).toHaveClass('overflow-hidden')
  })
})
