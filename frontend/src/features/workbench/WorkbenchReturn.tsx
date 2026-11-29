import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import { workbenchApi } from './api'
import { errorMessage } from '@/lib/errors'

export function WorkbenchReturn() {
  const { projectId } = useParams()
  const [params] = useSearchParams()
  const sourceId = projectId ?? params.get('thread')
  const navigate = useNavigate()
  const cache = useQueryClient()
  const resolve = useMutation({
    mutationFn: () => workbenchApi.resolve(projectId ? 'project' : 'document', sourceId!),
    onSuccess: ({ conversation_id }) => {
      void cache.invalidateQueries({ queryKey: ['workbench-history'] })
      navigate(`/create?conversation=${conversation_id}`)
    },
  })
  if (!sourceId) return null
  return <button type="button" disabled={resolve.isPending} onClick={() => resolve.mutate()}
    title={resolve.error ? errorMessage(resolve.error) : '回到所属工作台会话，继续使用其他能力'}
    className="shrink-0 text-xs text-ink-muted hover:text-accent disabled:opacity-40">{resolve.error ? '重试返回工作台' : '工作台会话'}</button>
}
