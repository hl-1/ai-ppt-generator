import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { knowledgeApi } from '@/features/knowledge/api'
import { errorMessage } from '@/lib/errors'

export function KnowledgeScopePicker({ selected, onChange, disabled }: { selected: string[]; onChange: (ids: string[]) => void; disabled: boolean }) {
  const spaces = useQuery({ queryKey: ['knowledge-spaces'], queryFn: knowledgeApi.spaces })
  return <section aria-label="知识资料范围" className="mb-3 rounded-xl border border-line p-3 text-sm">
    <p className="mb-2 text-xs text-ink-muted">选择这次回答使用的知识库</p>
    {spaces.isPending && <p role="status">正在加载知识库…</p>}
    {spaces.error && <p role="alert" className="text-negative">{errorMessage(spaces.error)} <button type="button" onClick={() => void spaces.refetch()}>重试</button></p>}
    <div className="flex flex-wrap gap-3">{spaces.data?.map((space) => <label key={space.id} className="flex items-center gap-1.5">
      <input type="checkbox" checked={selected.includes(space.id)} disabled={disabled} onChange={(event) => onChange(event.target.checked ? [...selected, space.id].slice(0, 30) : selected.filter((id) => id !== space.id))} />{space.name}
    </label>)}</div>
    {!spaces.isPending && !spaces.data?.length && <Link to="/knowledge" className="text-accent">先导入知识资料</Link>}
  </section>
}
