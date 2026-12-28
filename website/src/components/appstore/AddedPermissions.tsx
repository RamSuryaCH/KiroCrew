/**
 * What a new version of an app gains at once, one box or line per permission, in the
 * trust prompt's own words. Shown before an Update, and inside the trust prompt when
 * that update needs trust as well, so one yes covers both. A permission this page has
 * no words for is shown by its manifest name, never left out.
 */
import type { ReactNode } from 'react'
import { Cpu, EyeOff, MessagesSquare, Plug, Webhook, type LucideIcon } from 'lucide-react'

import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { chatLaunchLine, chatLaunchScopeLine, knownChatLaunch } from './chatLaunch'
import { desktopRequestOf, type DesktopRequest } from './desktopRequest'
import { memoryAccessLabel } from './memoryAccessLabel'
import TrustAppDesktopBox from './TrustAppDesktopBox'
import type { AddedPermissionSet } from './updateAsk'

const CODE = 'max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text'

function Box({ Icon, heading, children }: { Icon: LucideIcon; heading: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3">
      <div className="flex items-center gap-2 font-semibold text-text">
        <Icon size={14} className="shrink-0" />
        <span>{heading}</span>
      </div>
      {children}
    </div>
  )
}

const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [])

/** The added part of the `desktop` block; one that only adds a shortcut has no window. */
function addedDesktop(desktop: AddedPermissionSet['desktop']): DesktopRequest | undefined {
  if (!desktop) return undefined
  return desktopRequestOf({ desktop: { shortcuts: desktop.shortcuts, windows: desktop.windows?.length ? desktop.windows : [{}] } })
}

type Item = Record<string, unknown>
const items = (value: unknown): Item[] => (Array.isArray(value) ? value.filter((v): v is Item => !!v && typeof v === 'object') : [])

/** The keys a shortcut takes, with a platform's own where the manifest names some. */
const keysOf = ({ accelerator, platformAccelerators }: Item): string[] => {
  const own = platformAccelerators && typeof platformAccelerators === 'object' ? Object.values(platformAccelerators) : []
  return strings([accelerator, ...own])
}

function AddedDesktop({ desktop }: { desktop: NonNullable<AddedPermissionSet['desktop']> }) {
  const keys = [...new Set(items(desktop.shortcuts).flatMap(keysOf))]
  return (
    <div data-permission="desktop" className="flex flex-col gap-1.5">
      <TrustAppDesktopBox request={addedDesktop(desktop)} />
      {items(desktop.windows).some(window => window.openOnEnable === true) && (
        <p className="text-text leading-relaxed">{i18nT('components.appstore.updateAsk.opens_by_itself')}</p>
      )}
      {keys.length > 0 && <div className="flex flex-wrap gap-1">{keys.map(key => <code key={key} className={CODE}>{key}</code>)}</div>}
    </div>
  )
}

function permissionLine(app: string, family: string, value: unknown): ReactNode {
  const text = (line: string) => <p className="text-text leading-relaxed">{line}</p>
  switch (family) {
    case 'chatLaunch': {
      const launch = knownChatLaunch(value)
      if (!launch) break
      return (
        <Box Icon={MessagesSquare} heading={i18nT('components.appstore.trustAppModal.chat_launch_heading')}>
          {text(chatLaunchLine(launch, 'trust'))}
          <p className="text-muted leading-relaxed">{chatLaunchScopeLine(launch)}</p>
        </Box>
      )
    }
    case 'chatSlots':
      return <Box Icon={MessagesSquare} heading={i18nT('components.appstore.trustAppModal.chat_slots_heading')}>{text(i18nT('components.appstore.trustAppModal.chat_slots_desc'))}</Box>
    case 'hiddenSessions':
      return <Box Icon={EyeOff} heading={i18nT('components.appstore.trustAppModal.hidden_sessions_heading')}>{text(i18nT('components.appstore.trustAppModal.hidden_sessions_desc'))}</Box>
    case 'sandboxedChildren':
      return <Box Icon={Cpu} heading={i18nT('components.appstore.trustAppModal.sandboxed_children_heading')}>{text(i18nT('components.appstore.trustAppModal.sandboxed_children_desc'))}</Box>
    case 'webhookSource':
      return <Box Icon={Webhook} heading={i18nT('components.appstore.trustAppModal.webhook_source_heading')}>{text(i18nT('components.appstore.trustAppModal.webhook_source_desc', { source: app }))}</Box>
    case 'mcpInventory':
      return <Box Icon={Plug} heading={i18nT('components.appstore.trustAppModal.mcp_inventory_heading')}>{text(i18nT('components.appstore.trustAppModal.mcp_inventory_desc'))}</Box>
    case 'mcpTools':
      if (strings(value).length === 0) return text(i18nT('components.appstore.updateAsk.mcp_tools_all'))
      return (
        <Box Icon={Plug} heading={i18nT('pages.appDetailPage.mcp_tools')}>
          <div className="flex flex-wrap gap-1">{strings(value).map(tool => <code key={tool} className={CODE}>{tool}</code>)}</div>
        </Box>
      )
    case 'spawn': return text(i18nT('components.appstore.updateAsk.spawn'))
    case 'jobs': return text(i18nT('components.appstore.updateAsk.jobs'))
    case 'agentTurns': return text(i18nT('components.appstore.updateAsk.agent_turns'))
    case 'proposeCrewmate': return text(i18nT('components.appstore.updateAsk.propose_crewmate'))
    case 'exposeToApps': return text(i18nT('components.appstore.updateAsk.expose_to_apps', { apps: fmtList(strings(value)) }))
    case 'storage': return text(i18nT('pages.appDetailPage.storage_yes'))
    case 'cron': return text(i18nT('pages.appDetailPage.cron_yes'))
    case 'network': return text(i18nT('pages.appDetailPage.network_yes'))
    case 'memory': return text(memoryAccessLabel(String(value)))
  }
  return <code className={CODE}>{family}</code>
}

export default function AddedPermissions({ app, added }: { app: string; added: AddedPermissionSet }) {
  return (
    <div className="flex flex-col gap-2.5 text-[13px]" data-testid="added-permissions">
      <p className="text-text leading-relaxed">{i18nT('components.appstore.updateAsk.lead')}</p>
      {Object.entries(added.permissions ?? {}).map(([family, value]) => (
        <div key={family} data-permission={family}>{permissionLine(app, family, value)}</div>
      ))}
      {added.desktop && <AddedDesktop desktop={added.desktop} />}
    </div>
  )
}
