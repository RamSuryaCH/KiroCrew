/** What an update adds: every permission the gateway can name has words, in both windows. */
import { cleanup, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import AddedPermissions from './AddedPermissions'
import TrustAppModal from './TrustAppModal'
import { addedBy, updateAskOf, withUpdateAsk, type AddedPermissionSet } from './updateAsk'

// Written for the gateway's own test (`test/test_app_update_ask.py`): each permission it asks for.
const ADDED = JSON.parse(readFileSync(join(__dirname, '../../../../test/fixtures/app_update_added.json'), 'utf8')) as Required<AddedPermissionSet>
const names = [...Object.keys(ADDED.permissions), 'desktop']
const ask = { version: '2.0.0', added: ADDED, consent: 'abc' }

afterEach(cleanup)

const listed = (root: HTMLElement) => [...root.querySelectorAll('[data-permission]')].map(row => row.getAttribute('data-permission'))

describe('AddedPermissions', () => {
  it('has words for each permission an update can add', () => {
    render(<AddedPermissions app="demo" added={ADDED} />)
    const root = screen.getByTestId('added-permissions')
    expect(listed(root)).toEqual(names)
    for (const name of names) {
      const row = root.querySelector(`[data-permission="${name}"]`) as HTMLElement
      expect(within(row).queryByText(name), name).toBeNull()
      expect(row.textContent?.trim(), name).not.toBe('')
    }
  })

  it('shows one it has no words for by its name', () => {
    render(<AddedPermissions app="demo" added={{ permissions: { somethingNew: true } }} />)
    expect(screen.getByText('somethingNew')).toBeInTheDocument()
  })

  it('names a shortcut that comes with no new window', () => {
    render(<AddedPermissions app="demo" added={{ desktop: { shortcuts: ADDED.desktop.shortcuts } }} />)
    expect(screen.getByTestId('trust-desktop-box')).toBeInTheDocument()
  })

  it('names the keys of a shortcut on every platform, and a window that opens by itself', () => {
    const shortcut = { id: 'toggle', accelerator: 'Alt+M', platformAccelerators: { macos: 'Command+Shift+M' } }
    const { rerender } = render(<AddedPermissions app="demo" added={{ desktop: { shortcuts: [shortcut] } }} />)
    expect(screen.getByText('Alt+M')).toBeInTheDocument()
    expect(screen.getByText('Command+Shift+M')).toBeInTheDocument()
    expect(screen.queryByText(/opens by itself/)).toBeNull()
    rerender(<AddedPermissions app="demo" added={{ desktop: { windows: [{ id: 'pet', kind: 'overlay', openOnEnable: true }] } }} />)
    expect(screen.getByText(/opens by itself/)).toBeInTheDocument()
  })

  it('is listed whole in the trust window, so its yes covers both', () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <TrustAppModal app={{ name: 'demo', retryInstalls: true, replacesInstalled: true, adds: ask }}
          pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />
      </QueryClientProvider>,
    )
    expect(listed(within(screen.getByRole('dialog')).getByTestId('added-permissions'))).toEqual(names)
  })
})

describe('updateAsk', () => {
  const refused = Object.assign(new Error('asks for more'), { body: JSON.stringify({ code: 'app_update_adds_permissions', ...ask }) })

  it('reads the list off a rejected call, a stream result and a trust refusal', () => {
    expect(updateAskOf(refused)).toEqual(ask)
    expect(updateAskOf({ code: 'app_update_adds_permissions', ...ask })).toEqual(ask)
    const trust = { code: 'app_execution_denied', ...ask }
    expect([updateAskOf(trust), addedBy(trust)]).toEqual([null, ask])
    expect(addedBy(new Error('x'))).toBeNull()
  })

  it('repeats the call with the yes, and asks again when the list changed', async () => {
    const call = vi.fn()
      .mockRejectedValueOnce(refused)
      .mockResolvedValueOnce({ code: 'app_update_adds_permissions', ...ask, consent: 'def' })
      .mockResolvedValueOnce({ ok: true })
    const asked = vi.fn().mockResolvedValue(true)
    expect(await withUpdateAsk(call, asked)).toEqual({ declined: false, result: { ok: true } })
    expect(call.mock.calls).toEqual([[undefined], ['abc'], ['def']])
    expect(asked).toHaveBeenCalledTimes(2)
  })

  it('stops at a no, and passes any other failure on', async () => {
    const call = vi.fn().mockRejectedValue(refused)
    expect(await withUpdateAsk(call, () => Promise.resolve(false))).toEqual({ declined: true })
    expect(call).toHaveBeenCalledTimes(1)
    await expect(withUpdateAsk(() => Promise.reject(new Error('busy')), () => Promise.resolve(true))).rejects.toThrow('busy')
  })
})
