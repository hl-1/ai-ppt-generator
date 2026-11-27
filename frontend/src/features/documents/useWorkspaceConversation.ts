import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { useRef } from 'react'
import { activeDocumentRun, documentApi, type DocumentRun, type DocumentTemplate } from './api'
import type { WorkspacePlugin } from './plugins'

type FileSelection = { id: string; name: string }

export function useWorkspaceConversation(runId: string | null) {
  const navigate = useNavigate()
  const cache = useQueryClient()
  const request = useRef<{ signature: string; key: string } | null>(null)
  const uploaded = useRef(new WeakMap<File, string>())
  const turns = useQuery({
    queryKey: ['workspace-conversation', runId],
    queryFn: () => documentApi.conversation(runId!),
    enabled: !!runId,
    refetchInterval: (query) =>
      activeDocumentRun(query.state.data?.at(-1)) ? 1200 : false,
  })
  const latest = turns.data?.at(-1)
  const send = useMutation({
    mutationFn: async ({ instruction, plugin, files, picks, template }: {
      instruction: string; plugin?: WorkspacePlugin; files: File[]; picks: FileSelection[]; template?: DocumentTemplate;
    }) => {
      if (files.length + picks.length > 12) throw new Error('每条消息最多添加 12 个文件。')
      const file_ids = picks.map(({ id }) => id)
      for (const file of files) {
        let id = uploaded.current.get(file)
        if (!id) {
          id = (await documentApi.upload(file)).id
          uploaded.current.set(file, id)
        }
        file_ids.push(id)
      }
      if (!file_ids.length && latest) {
        const lastFiles = latest.result.files?.map((file) => file.file_id)
        file_ids.push(...(lastFiles?.length ? lastFiles : latest.request.file_ids).slice(0, 12))
      }
      const body: DocumentRun['request'] = {
        mode: template ? 'create' : 'auto', plugin: plugin ?? 'auto', instruction: instruction || '阅读这些文件并概括内容。',
        file_ids, ...(latest ? { parent_run_id: latest.id } : {}),
        ...(template ? { template_id: template.template_id, template_version: template.version } : {}),
      }
      const signature = JSON.stringify(body)
      if (request.current?.signature !== signature) request.current = { signature, key: crypto.randomUUID() }
      return documentApi.start({ ...body, request_key: request.current.key })
    },
    onSuccess: (run) => {
      cache.setQueryData(['workspace-conversation', run.id], [...(turns.data ?? []), run])
      request.current = null
      void cache.invalidateQueries({ queryKey: ['workspace-history'] })
      navigate(`/create?thread=${run.id}`, { replace: !!runId })
    },
  })
  const cancel = useMutation({
    mutationFn: documentApi.cancel,
    onSuccess: (run) => {
      cache.setQueryData<DocumentRun[]>(['workspace-conversation', runId], (old) =>
        old?.map((turn) => turn.id === run.id ? run : turn),
      )
      void cache.invalidateQueries({ queryKey: ['workspace-history'] })
    },
  })
  return { turns, latest, send, cancel }
}
