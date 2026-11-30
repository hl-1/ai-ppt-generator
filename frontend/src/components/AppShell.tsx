import { desktopBridge } from '@/features/desktop/bridge'
import { projectTitle } from '@/features/projects/title'
import {
  AlertCircle,
  BookOpen,
  FolderOpen,
  LogOut,
  PanelLeft,
  Search,
  Settings2,
  SquarePen,
} from 'lucide-react'
import { createContext, type ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router'
import { BrandMark } from '@/components/BrandMark'
import { useAuthStore } from '@/features/auth/store'
import { useProjects } from '@/features/projects/api'
import { documentApi } from '@/features/documents/api'
import { workbenchApi, type ConversationMetadata, type WorkbenchConversation, type WorkbenchHistory } from '@/features/workbench/api'
import { groupConversations, type HistoryItem } from '@/features/workbench/history'
import { ConversationHistoryItem } from '@/features/workbench/ConversationHistoryItem'
import { ConversationTitleContext } from '@/features/workbench/titleContext'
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
  const attemptedTitles = useRef(new Set<string>())
  const readNavigation = useRef('')
  const [historyError, setHistoryError] = useState('')
  const syncMetadata = useCallback((updated: ConversationMetadata) => {
    queryClient.setQueryData<WorkbenchHistory[]>(['workbench-history'], (items) => items?.map((item) => item.id === updated.id ? { ...item, ...updated } : item))
    queryClient.setQueriesData<WorkbenchConversation>({ queryKey: ['workbench-conversation', updated.id] }, (item) => item && { ...item, ...updated })
  }, [queryClient])
  const activeItem = workbench.data?.find((item) => item.id === activeConversation || item.sources.some((source) =>
    (source.kind === 'project' && location.pathname === `/projects/${source.id}`)
    || (source.kind === 'document' && source.id === activeThread)))
  const activeId = activeItem?.id
  useEffect(() => {
    if (!activeId || readNavigation.current === `${location.key}:${activeId}`) return
    readNavigation.current = `${location.key}:${activeId}`
    if (activeItem?.is_unread) {
      void workbenchApi.update(activeId, { is_unread: false }).then(syncMetadata)
        .catch((error: Error) => setHistoryError(error.message))
    }
  }, [activeId, activeItem?.is_unread, location.key, syncMetadata])
  useEffect(() => {
    for (const item of workbench.data?.filter((item) => item.needs_title_generation).slice(0, 3) ?? []) {
      const key = `${item.id}:${item.title_generation_key}`
      if (attemptedTitles.current.has(key)) continue
      attemptedTitles.current.add(key)
      void workbenchApi.name(item.id).then(syncMetadata).catch(() => {
        attemptedTitles.current.delete(key)
      })
    }
  }, [workbench.data, syncMetadata])
  const updateConversation = async (item: HistoryItem, patch: { title?: string; pinned?: boolean; is_unread?: boolean }) => {
    const id = item.conversationId ?? (await workbenchApi.resolve(item.source!.kind, item.source!.id)).conversation_id
    if (patch.is_unread && (item.href === location.pathname
      || item.href === `/create?thread=${activeThread}` || item.href === `/create?conversation=${activeConversation}`)) {
      readNavigation.current = `${location.key}:${id}`
    }
    syncMetadata(await workbenchApi.update(id, patch))
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['workbench-history'] }),
      queryClient.invalidateQueries({ queryKey: ['workbench-conversation', id] }),
    ])
  }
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
      if (event.defaultPrevented || (event.target instanceof Element && event.target.closest('[role="menu"], [role="dialog"]'))) return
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
  const groups = groupConversations([
    ...(workbench.data ?? []).filter((item) => item.display_title.toLowerCase().includes(term)).map((item) => ({
      id: item.id, conversationId: item.id, title: item.display_title, updatedAt: item.updated_at,
      pinnedAt: item.pinned_at, isUnread: item.is_unread, running: item.running, href: `/create?conversation=${item.id}`,
    })),
    ...(projects.data ?? []).filter((project) =>
      !linkedSources.has(`project:${project.id}`) && [projectTitle(project), project.title].some((title) => title.toLowerCase().includes(term)),
    ).map((project) => ({
      id: project.id, title: projectTitle(project), updatedAt: project.updated_at,
      running: project.status === 'generating', href: `/projects/${project.id}`, source: { kind: 'project' as const, id: project.id },
    })),
    ...(workspace.data ?? []).filter((item) => !linkedSources.has(`document:${item.id}`) && !linkedSources.has(`document:${item.run_id}`) && item.title.toLowerCase().includes(term)).map((item) => ({
      id: item.id, title: item.title, updatedAt: item.updated_at,
      running: item.status === 'queued' || item.status === 'running', href: `/create?thread=${item.run_id}`, source: { kind: 'document' as const, id: item.run_id },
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
            {historyError && <p role="alert" className="px-3 py-2 text-sm text-negative">{historyError}</p>}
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
                  return <ConversationHistoryItem key={item.id} item={item} active={active} update={updateConversation}
                    read={(selected) => {
                      if (selected.isUnread) void updateConversation(selected, { is_unread: false })
                        .catch((error: Error) => setHistoryError(error.message))
                    }} />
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
          <ConversationTitleContext value={activeItem?.display_title}>
          <ConversationTasksProvider key={user?.id} scope={location.pathname + '?' + ['conversation', 'thread', 'batch'].map((key) => new URLSearchParams(location.search).get(key) ?? '').join(':')}>
            {children}
          </ConversationTasksProvider>
          </ConversationTitleContext>
        </main>
      </div>
    </SidebarContext>
  )
}
