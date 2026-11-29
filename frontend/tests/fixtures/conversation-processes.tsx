import { useRef, useState } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { ConversationTasksProvider, ConversationProcessPortal, ConversationProcessPanel } from '../../src/components/ConversationTasks'
import { useConversationMutation } from '../../src/components/conversationTaskContext'
import { ConversationLog } from '../../src/components/ConversationLog'
import { ConversationHeader, PreviewToggle, WorkspaceLayout } from '../../src/components/WorkspaceLayout'
import '../../src/index.css'

export function Tool({ operation }: { operation: () => Promise<void> }) {
  const [confirming, setConfirming] = useState(false)
  const request = useConversationMutation({ mutationFn: operation }, '导出布局验收', '文件已生成。')
  return <>
    <button onClick={() => request.mutate()}>开始验收请求</button>
    <button onClick={() => setConfirming(true)}>打开确认面板</button>
    {confirming && <ConversationProcessPanel title="确认验收" onClose={() => setConfirming(false)}><p>确认操作在对话中展示。</p></ConversationProcessPanel>}
    <ConversationProcessPortal><p role="status">来自工具的执行记录</p></ConversationProcessPortal>
  </>
}

export function Fixture() {
  const [scope, setScope] = useState('a')
  const [tool, setTool] = useState(true)
  const pending = useRef<{ resolve: () => void; reject: (cause: Error) => void } | null>(null)
  return <QueryClientProvider client={useState(() => new QueryClient())[0]}><MemoryRouter>
    <ConversationTasksProvider scope={scope}>
      <div className="flex h-screen flex-col">
        <nav className="flex shrink-0 gap-4 p-3">
          <button onClick={() => setTool(!tool)}>切换工具面板</button>
          <button onClick={() => pending.current?.resolve()}>完成请求</button>
          <button onClick={() => pending.current?.reject(new Error('验收请求失败'))}>失败请求</button>
          <button onClick={() => setScope(scope === 'a' ? 'b' : 'a')}>切换会话（{scope}）</button>
        </nav>
        <WorkspaceLayout chat={<><ConversationHeader title="进程展示回归" badge={null} showStatus={false} />
          <ConversationLog projectId={scope}><p>中间对话</p></ConversationLog></>}>
          <header className="workspace-panel-header"><h2 className="flex-1">成果预览</h2><PreviewToggle placement="preview" /></header>
          {tool && <Tool operation={() => new Promise<void>((resolve, reject) => { pending.current = { resolve, reject } })} />}
        </WorkspaceLayout>
      </div>
    </ConversationTasksProvider>
  </MemoryRouter></QueryClientProvider>
}
