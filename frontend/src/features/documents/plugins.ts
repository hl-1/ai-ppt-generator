import { FileSpreadsheet, FileText, PanelsTopLeft, ScrollText } from 'lucide-react'

export const workspacePlugins = {
  documents: { label: '文档', description: '创建和编辑 Word 文档', icon: FileText, tone: 'text-blue-700 bg-blue-500/12' },
  pdf: { label: 'PDF', description: '阅读扫描件、转换和处理页面', icon: ScrollText, tone: 'text-rose-700 bg-rose-500/12' },
  spreadsheets: { label: '表格', description: '创建和编辑 Excel 工作簿', icon: FileSpreadsheet, tone: 'text-emerald-700 bg-emerald-500/12' },
  presentations: { label: '演示文稿', description: '制作演示或处理 PPTX 文件', icon: PanelsTopLeft, tone: 'text-amber-800 bg-amber-500/15' },
} as const

export type WorkspacePlugin = keyof typeof workspacePlugins
export const WORKSPACE_UPLOAD = '.docx,.pdf,.md,.markdown,.png,.jpg,.jpeg,.xlsx,.pptx,.txt,.html,.htm,.tex,.latex'

export const workspaceAgents: Record<string, string> = {
  'text-assistant': '文字助手',
  'document-editor': '文档 Agent',
  'pdf-editor': 'PDF Agent',
  'spreadsheet-editor': '表格 Agent',
  'presentation-editor': '演示文稿 Agent',
}
