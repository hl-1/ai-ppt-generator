export interface DesktopProposal {
  proposal_id: string; run_id: string; revision: number; operation: 'save' | 'delete';
  state: string; suggested_path: string; filename?: string; file_id?: string;
}
export interface DesktopBridge {
  version: number
  apiOrigin: string
  proposals(): Promise<DesktopProposal[]>
  propose(run_id: string, file_id: string): Promise<DesktopProposal>
  perform(proposal_id: string, target?: { grant_id: string; relative: string }): Promise<unknown>
  status(): Promise<{ online: boolean; service: string; version: string; local: { capabilities: string[] } }>
  session(): Promise<{ authenticated: boolean; user: { id: string; email: string } | null }>
  logout(): Promise<boolean>
  local<T>(method: string, args?: Record<string, unknown>): Promise<T>
  onSessionChanged(listener: () => void): () => void
}
declare global { interface Window { desktop?: DesktopBridge } }
export const desktopBridge = typeof window === 'undefined' ? undefined : window.desktop
export function apiURL(path: string) { return `${desktopBridge?.apiOrigin ?? ''}/api/v1${path}` }
