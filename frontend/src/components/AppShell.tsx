import { desktopBridge } from '@/features/desktop/bridge'
import { projectTitle } from '@/features/projects/title'
import {
  AlertCircle,
  BookOpen,
  FolderOpen,
  LogOut,
  MessageSquare,
  PanelLeft,
  Search,
  Settings2,
  SquarePen,
} from 'lucide-react'
import { createContext, type ReactNode, useContext, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router'
import { BrandMark } from '@/components/BrandMark'
import { useAuthStore } from '@/features/auth/store'
import { useProjects } from '@/features/projects/api'
import { documentApi } from '@/features/documents/api'
import { workbenchApi } from '@/features/workbench/api'
import { ConversationTasksProvider } from './ConversationTasks'
import { cn } from '@/lib/utils'

const SidebarContext = createContext({ toggle: () => {}, open: true })

export function SidebarToggle() {
  const { toggle, open } = useContext(SidebarContext)
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={open ? '收起历史会话' : '展开历史会话'}
      aria-expanded={open}
      aria-controls="workspace-history"
      title={open ? '收起历史会话' : '展开历史会话'}
      data-history-toggle
      className="workspace-icon-button sidebar-content-toggle"
    >
      <PanelLeft className="size-4.5" />
    </button>
  )
}

interface HistoryItem {
  id: string
  href: string
  title: string
  updatedAt: string
  running: boolean
}

function groupConversations(items: HistoryItem[]) {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const yesterday = new Date(today)
  yesterday.setDate(yesterday.getDate() - 1)
  const week = new Date(today)
  week.setDate(week.getDate() - 7)
  const groups = ['今天', '昨天', '最近 7 天', '更早'].map((label) => ({
    label,
    items: [] as HistoryItem[],
  }))
  for (const project of [...items].sort(
    (a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt),
  )) {
    const date = Date.parse(project.updatedAt)
    groups[date >= +today ? 0 : date >= +yesterday ? 1 : date >= +week ? 2 : 3].items.push(
      project,
    )
  }
  return groups.filter((group) => group.items.length)
}

/** 所有创作阶段共用历史导航，切换大纲与画布时保留外壳。 */
export function AppShell({ children }: { children: ReactNode }) {
  const location = useLocation()
  const projects = useProjects()
  const workbench = useQuery({ queryKey: ['workbench-history'], queryFn: workbenchApi.history,
    refetchInterval: 3000 })
  const workspace = useQuery({
    queryKey: ['workspace-history'], queryFn: documentApi.conversations,
    refetchInterval: (query) => query.state.data?.some((item) =>
      item.status === 'queued' || item.status === 'running') ? 2500 : false,
  })
  const activeThread = new URLSearchParams(location.search).get('thread')
  const activeConversation = new URLSearchParams(location.search).get('conversation')
  const user = useAuthStore((state) => state.user)
  const logout = useAuthStore((state) => state.logout)
  const queryClient = useQueryClient()
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem('aippt.sidebar-collapsed') === 'true'
    } catch {
      return false
    }
  })
  const [mobileOpen, setMobileOpen] = useState(false)
  const [desktop, setDesktop] = useState(() => window.matchMedia('(min-width: 1024px)').matches)
  const [search, setSearch] = useState('')
  const [searchOpen, setSearchOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  const searchButtonRef = useRef<HTMLButtonElement>(null)
  const focusToggle = useRef(false)
  const sidebarOpen = desktop ? !collapsed : mobileOpen
  const toggle = () => {
    focusToggle.current = true
    if (desktop) setCollapsed((value) => !value)
    else setMobileOpen((value) => !value)
  }

  useEffect(() => {
    const media = window.matchMedia('(min-width: 1024px)')
    const update = () => setDesktop(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  useEffect(() => {
    if (!focusToggle.current) return
    focusToggle.current = false
    const controls = rootRef.current?.querySelectorAll<HTMLButtonElement>('[data-history-toggle]')
    Array.from(controls ?? [])
      .find((button) => button.getClientRects().length > 0 && !button.closest('[inert]'))
      ?.focus()
  }, [collapsed, mobileOpen])

  useEffect(() => {
    try {
      localStorage.setItem('aippt.sidebar-collapsed', String(collapsed))
    } catch {
      /* 导航仍可在禁用存储时使用。 */
    }
  }, [collapsed])
  useEffect(() => {
    setMobileOpen(false)
    setSearchOpen(false)
    setSearch('')
  }, [location.key])
  useEffect(() => {
    if (searchOpen && sidebarOpen) searchRef.current?.focus()
    else if (!sidebarOpen) {
      setSearchOpen(false)
      setSearch('')
    }
  }, [searchOpen, sidebarOpen])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setCollapsed(false)
        setMobileOpen(!desktop)
        setSearchOpen(true)
        searchRef.current?.focus()
      }
      if (event.key === 'Escape') {
        if (searchOpen) {
          setSearchOpen(false)
          setSearch('')
          searchButtonRef.current?.focus()
        } else {
          setMobileOpen(false)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [desktop, searchOpen])

  const term = search.trim().toLowerCase()
  const linkedSources = new Set(workbench.data?.flatMap((item) => item.sources.map((source) => `${source.kind}:${source.id}`)))
  const workbenchTitle = (item: NonNullable<typeof workbench.data>[number]) => {
    const project = item.sources.find((source) => source.kind === 'project')
    const known = projects.data?.find((candidate) => candidate.id === project?.id)
    return known && ['新建演示文稿', '新建对话'].includes(item.title) ? projectTitle(known) : item.title
  }
  const groups = groupConversations([
    ...(workbench.data ?? []).filter((item) => workbenchTitle(item).toLowerCase().includes(term)).map((item) => ({
      id: item.id, title: workbenchTitle(item), updatedAt: item.updated_at, running: item.running, href: `/create?conversation=${item.id}`,
    })),
    ...(projects.data ?? []).filter((project) =>
      !linkedSources.has(`project:${project.id}`) && [projectTitle(project), project.title].some((title) => title.toLowerCase().includes(term)),
    ).map((project) => ({
      id: project.id, title: projectTitle(project), updatedAt: project.updated_at,
      running: project.status === 'generating', href: `/projects/${project.id}`,
    })),
    ...(workspace.data ?? []).filter((item) => !linkedSources.has(`document:${item.id}`) && !linkedSources.has(`document:${item.run_id}`) && item.title.toLowerCase().includes(term)).map((item) => ({
      id: item.id, title: item.title, updatedAt: item.updated_at,
      running: item.status === 'queued' || item.status === 'running', href: `/create?thread=${item.run_id}`,
    })),
  ])

  return (
    <SidebarContext value={{ toggle, open: sidebarOpen }}>
      <div ref={rootRef} className={cn('app-workspace', collapsed && 'history-collapsed')}>
        {mobileOpen && (
          <button
            type="button"
            aria-label="关闭历史会话"
            className="history-backdrop"
            onClick={() => setMobileOpen(false)}
          />
        )}
        <aside
          id="workspace-history"
          aria-label="历史会话"
          inert={!sidebarOpen}
          className={cn('history-sidebar', mobileOpen && 'history-mobile-open')}
        >
          <div className="history-header flex h-16 shrink-0 items-center gap-1 px-3">
            <Link to="/create" className="flex min-w-0 flex-1 items-center gap-1.5">
              <BrandMark className="size-8 shrink-0" />
              <span className="truncate text-base font-bold tracking-tight">AI 工作台</span>
            </Link>
            <Link to="/create" aria-label="新建对话" title="新建对话" className="workspace-icon-button">
              <SquarePen className="size-4" />
            </Link>
            <button
              ref={searchButtonRef}
              type="button"
              aria-label="搜索对话"
              aria-expanded={searchOpen}
              aria-controls={searchOpen ? 'workspace-history-search' : undefined}
              aria-keyshortcuts="Meta+K Control+K"
              title="搜索对话（⌘ / Ctrl + K）"
              onClick={() => {
                setSearchOpen(!searchOpen)
                if (searchOpen) setSearch('')
              }}
              className="workspace-icon-button aria-expanded:bg-surface-soft"
            >
              <Search className="size-4" />
            </button>
            <button
              type="button"
              onClick={toggle}
              aria-label="收起历史会话"
              aria-expanded={sidebarOpen}
              aria-controls="workspace-history"
              title="收起历史会话"
              data-history-toggle
              className="workspace-icon-button"
            >
              <PanelLeft className="size-4.5" />
            </button>
          </div>
          {searchOpen && <div className="shrink-0 px-3 pb-3">
            <div id="workspace-history-search" className="flex h-9 items-center gap-2 rounded-lg border border-line bg-white/40 px-2.5 focus-within:border-line-strong">
              <Search className="size-3.5 shrink-0 text-ink-muted" />
              <input
                ref={searchRef}
                aria-label="搜索对话"
                placeholder="搜索对话"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-ink-muted"
              />
            </div>
          </div>}
          <nav
            className="scrollbar-slim min-h-0 flex-1 overflow-y-auto px-2 pb-4"
            aria-label="对话列表"
          >
            {(projects.isPending || workspace.isPending || workbench.isPending) && (
              <p role="status" className="px-3 py-4 text-sm text-ink-muted">
                正在加载对话…
              </p>
            )}
            {(projects.isError || workspace.isError || workbench.isError) && (
              <div role="alert" className="px-3 py-4 text-sm leading-relaxed text-negative">
                <AlertCircle className="mb-2 size-4" />
                对话加载失败。
                <button
                  type="button"
                  className="ml-1 underline"
                  onClick={() => { void projects.refetch(); void workspace.refetch(); void workbench.refetch() }}
                >
                  重试
                </button>
              </div>
            )}
            {!projects.isPending && !workspace.isPending && !projects.isError && !workspace.isError && !groups.length && (
              <p className="px-3 py-4 text-sm leading-relaxed text-ink-muted">
                {search ? '没有找到相关对话' : '还没有对话，从一个新想法开始吧。'}
              </p>
            )}
            {groups.map((group) => (
              <section key={group.label} className="mb-5">
                <h2 className="mb-1.5 px-3 text-[13px] font-medium text-ink-muted">
                  {group.label}
                </h2>
                {group.items.map((item) => {
                  const active = item.href === location.pathname
                    || (!!activeThread && item.href === `/create?thread=${activeThread}`)
                    || (!!activeConversation && item.href === `/create?conversation=${activeConversation}`)
                    || !!workbench.data?.find((conversation) => conversation.id === item.id)?.sources.some((source) => source.kind === 'project' && location.pathname === `/projects/${source.id}`)
                  return <Link
                    key={item.id}
                    to={item.href}
                    title={item.title}
                    aria-current={active ? 'page' : undefined}
                    className={cn(
                      'mb-0.5 flex min-h-11 items-center gap-2.5 rounded-lg px-3 py-2.5 text-[15px] transition-colors hover:bg-black/4',
                      active && 'bg-black/6 font-medium',
                    )}
                  >
                    <MessageSquare className="size-3.5 shrink-0 text-ink-soft" />
                    <span className="min-w-0 flex-1 break-words leading-5">{item.title}</span>
                    {item.running && <span title="正在处理" className="size-1.5 shrink-0 animate-pulse rounded-full bg-orange-500" />}
                  </Link>
                })}
              </section>
            ))}
          </nav>
          <div className="shrink-0 px-3 pb-3">
            <Link to="/knowledge" aria-current={location.pathname === '/knowledge' ? 'page' : undefined} className="mb-2 flex h-10 items-center gap-2.5 rounded-lg px-2 text-sm text-ink-soft hover:bg-black/4 hover:text-ink"><BookOpen className="size-4" />我的知识库</Link>
            {desktopBridge && <Link to="/local-files" className="mb-2 flex h-10 items-center gap-2.5 px-2 text-sm text-ink-soft"><FolderOpen className="size-4" />本地文件与恢复</Link>}
            <Link
              to="/projects"
              aria-current={location.pathname === '/projects' ? 'page' : undefined}
              className="mb-3 flex h-11 items-center gap-2.5 border-t border-line px-2 text-[15px] text-ink-soft hover:text-ink"
            >
              <FolderOpen className="size-4" />
              所有演示文稿
            </Link>
            <details className="group relative border-t border-line pt-3">
              <summary className="flex cursor-pointer list-none items-center gap-2.5 rounded-lg p-1 text-[15px] hover:bg-black/4">
                <span className="grid size-8 shrink-0 place-items-center rounded-full bg-ink/80 text-sm font-semibold text-white">
                  {user?.email?.[0]?.toUpperCase() ?? 'U'}
                </span>
                <span className="min-w-0 flex-1 truncate">我的工作空间</span>
                <Settings2 className="size-4 text-ink-muted" />
              </summary>
              <div className="absolute right-0 bottom-full left-0 mb-2 overflow-hidden rounded-xl border border-line bg-surface p-1 shadow-pop">
                <p className="truncate px-3 py-3 text-sm text-ink-muted">{user?.email}</p>
                <button
                  type="button"
                  onClick={() => {
                    queryClient.clear()
                    logout()
                  }}
                  className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm hover:bg-surface-soft"
                >
                  <LogOut className="size-3.5" />
                  退出登录
                </button>
              </div>
            </details>
          </div>
        </aside>
        <main inert={!desktop && mobileOpen} className="min-h-0 min-w-0 flex-1 overflow-hidden">
          <ConversationTasksProvider key={user?.id} scope={location.pathname + '?' + ['conversation', 'thread', 'batch'].map((key) => new URLSearchParams(location.search).get(key) ?? '').join(':')}>
            {children}
          </ConversationTasksProvider>
        </main>
      </div>
    </SidebarContext>
  )
}
