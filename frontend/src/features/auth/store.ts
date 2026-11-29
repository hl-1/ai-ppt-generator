import { create } from 'zustand'
import { desktopBridge } from '@/features/desktop/bridge'
import { fetchCurrentUser, type TokenResponse, type UserPublic } from '@/features/auth/api'
import { tokenStore } from '@/features/auth/token'

interface AuthState {
  user: UserPublic | null
  /** 首屏用本地 token 换取用户信息期间为 true，用于避免受保护路由误判为未登录 */
  restoring: boolean
  applySession: (session: TokenResponse) => void
  restore: () => Promise<void>
  logout: () => void
}

export const useAuthStore = create<AuthState>((set) => ({
  user: null,
  restoring: !!desktopBridge || tokenStore.get() !== null,

  applySession: (session) => {
    if (!desktopBridge && session.access_token) tokenStore.set(session.access_token)
    set({ user: session.user, restoring: false })
  },

  restore: async () => {
    try {
      if (desktopBridge ? !(await desktopBridge.session()).authenticated : tokenStore.get() === null) {
        set({ user: null, restoring: false })
        return
      }
      set({ user: await fetchCurrentUser(), restoring: false })
    } catch {
      // token 已失效，请求层会清理它，这里只需回到未登录态
      set({ user: null, restoring: false })
    }
  },

  logout: () => {
    if (desktopBridge) void desktopBridge.logout().catch(() => set({ user: null, restoring: false }))
    tokenStore.clear()
    set({ user: null, restoring: false })
  },
}))
