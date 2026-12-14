import {useMemo} from 'react'
import {countFact, tableSortControls} from '@githubnext/projections-sdk/kit'
import type {Entity} from '@githubnext/projections-sdk/kit'
import {Code, ContentView, DataTable, EmptyDomain, useTableProps} from '@githubnext/projections-sdk/kit/react'
import type {RendererProps, ViewOptions} from '@githubnext/projections-sdk/kit/react'

type RouteData = {
  method?: string
  path?: string
  feature?: string
  boundary?: string
  auth?: string
  appCheck?: string
  rateLimit?: string
  dbRole?: string
  upstreams?: string[]
  handler?: string
  summary?: string
}

const BOUNDARY_ORDER: Record<string, number> = {
  kids: 0,
  account: 1,
  adult: 2,
  public: 3,
}

const BOUNDARY_META: Record<string, {title: string; prefix: string}> = {
  kids: {title: 'Kids Boundary', prefix: '/api/kids/*'},
  account: {title: 'Shared Account Boundary', prefix: '/api/me*'},
  adult: {title: 'Adult Authenticated Boundary', prefix: '/api/*'},
  public: {title: 'Public Boundary', prefix: '/api/*'},
}

function routeData(entity: Entity): RouteData {
  return (entity.data ?? {}) as RouteData
}

function noneToDash(value: string | undefined): string {
  if (!value || value === 'none') return '—'
  return value
}

function formatUpstreams(entity: Entity): string {
  const list = routeData(entity).upstreams
  if (!Array.isArray(list) || list.length === 0) return '—'
  return list.join(', ')
}

function formatAuth(entity: Entity): string {
  const auth = routeData(entity).auth
  if (!auth || auth === 'public') return 'public'
  if (auth === 'CurrentUserIncludingDeleted') return 'CurrentUser (incl. deleted)'
  return auth
}

const columns = [
  {
    id: 'endpoint',
    label: 'Endpoint',
    font: 'code' as const,
    width: 'fill' as const,
    value: (entity: Entity) => entity.label,
    sort: 'string' as const,
  },
  {
    id: 'feature',
    label: 'Feature',
    font: 'code' as const,
    width: 'fit' as const,
    value: (entity: Entity) => routeData(entity).feature ?? '—',
    sort: 'string' as const,
  },
  {
    id: 'auth',
    label: 'Auth',
    font: 'code' as const,
    width: 'fit' as const,
    value: formatAuth,
    sort: 'string' as const,
  },
  {
    id: 'appCheck',
    label: 'App Check',
    font: 'code' as const,
    width: 'fit' as const,
    value: (entity: Entity) => noneToDash(routeData(entity).appCheck),
    sort: 'string' as const,
  },
  {
    id: 'rateLimit',
    label: 'Rate Limit',
    font: 'code' as const,
    width: 'fit' as const,
    value: (entity: Entity) => noneToDash(routeData(entity).rateLimit),
    sort: 'string' as const,
  },
  {
    id: 'dbRole',
    label: 'DB Role',
    font: 'code' as const,
    width: 'fit' as const,
    value: (entity: Entity) => noneToDash(routeData(entity).dbRole),
    sort: 'string' as const,
  },
  {
    id: 'upstreams',
    label: 'Upstreams',
    font: 'code' as const,
    width: 'fit' as const,
    value: formatUpstreams,
    sort: 'string' as const,
  },
]

export const options: ViewOptions = {
  scope: {layout: 'fold'},
  subjectNoun: 'API boundary matrix',
  controls: tableSortControls({columns}),
  nouns: {
    route: {singular: 'endpoint', plural: 'endpoints'},
  },
  facts: ({model}) => [
    countFact(model.entities, {
      id: 'kids-routes',
      noun: {singular: 'kids route', plural: 'kids routes'},
      description: 'Endpoints isolated under /api/kids/*',
      key: entity => (routeData(entity).boundary === 'kids' ? entity.id : undefined),
    }),
    countFact(model.entities, {
      id: 'app-check-gated',
      noun: {singular: 'App Check gated', plural: 'App Check gated'},
      description: 'Endpoints requiring Firebase App Check verification',
      key: entity => {
        const ac = routeData(entity).appCheck
        return ac && ac !== 'none' ? entity.id : undefined
      },
    }),
    countFact(model.entities, {
      id: 'authenticated',
      noun: {singular: 'authenticated', plural: 'authenticated'},
      description: 'Endpoints requiring a verified user token',
      key: entity => {
        const auth = routeData(entity).auth
        return auth && auth !== 'public' ? entity.id : undefined
      },
    }),
  ],
}

export function View(props: RendererProps) {
  const {model} = props
  const tableProps = useTableProps(props)

  // Order rows by security boundary (kids -> account -> adult -> public), then path + method.
  const orderedRows = useMemo(() => {
    return [...model.entities].sort((a, b) => {
      const ea = a.after ?? a.before
      const eb = b.after ?? b.before
      const ba = BOUNDARY_ORDER[ea ? routeData(ea).boundary ?? 'public' : 'public'] ?? 99
      const bb = BOUNDARY_ORDER[eb ? routeData(eb).boundary ?? 'public' : 'public'] ?? 99
      if (ba !== bb) return ba - bb
      const pa = ea ? routeData(ea).path ?? ea.label : ''
      const pb = eb ? routeData(eb).path ?? eb.label : ''
      if (pa !== pb) return pa < pb ? -1 : 1
      const la = ea?.label ?? a.id
      const lb = eb?.label ?? b.id
      return la < lb ? -1 : la > lb ? 1 : 0
    })
  }, [model.entities])

  if (!orderedRows.length) {
    return <EmptyDomain>No FastAPI endpoints found in this revision.</EmptyDomain>
  }

  return (
    <ContentView>
      <DataTable
        {...tableProps}
        label="bookok-api endpoints by access and isolation boundary"
        columns={columns}
        rows={orderedRows}
        noun="endpoints"
        group={row => {
          const entity = row.after ?? row.before
          const key = entity ? routeData(entity).boundary ?? 'public' : 'public'
          const meta = BOUNDARY_META[key]
          return {
            key,
            label: meta ? (
              <>
                {meta.title} (<Code>{meta.prefix}</Code>)
              </>
            ) : (
              key
            ),
          }
        }}
      />
    </ContentView>
  )
}
